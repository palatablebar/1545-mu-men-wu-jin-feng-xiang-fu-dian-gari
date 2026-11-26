from argparse import ArgumentParser
from functools import lru_cache
import json
from pathlib import Path
from flask import Blueprint, Flask, current_app, request, render_template
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType

from .pipeline import DISPLAY, MODULES, execute, open_fixture, preview
from .bench_recount.retest import DEFAULT_RETEST_QUOTA

routes = Blueprint('hingepack', __name__)
CACHE = lru_cache(maxsize=10)(preview)


def failure(message, status=422, code='INVALID_BATCH'):
    return {'code':code, 'message':message},status


def seating(quantity, mode):
    if type(quantity) is not int or not 1 <= quantity <= 60:
        raise ValueError('复核额度限 1 至 60 的整数')
    if mode not in ('balanced','focus'):
        raise ValueError('派单模式不可用')
    return quantity,mode


def retest_seating(quantity):
    if type(quantity) is not int or not 0 <= quantity <= 60:
        raise ValueError('复测额度限 0 至 60 的整数')
    return quantity


@routes.route('/')
def home():
    return render_template('desk.html',display=DISPLAY,modules=MODULES)


@routes.route('/health')
def health():
    return dict(status='ok',service='hingepack')


@routes.route('/api/hingepack/overview')
def overview():
    return CACHE()


@routes.post('/api/hingepack/run')
def run_case():
    try:
        request_data=request.get_json()
    except (BadRequest,UnsupportedMediaType):
        return failure('应采用 JSON 单据',400,'INVALID_JSON')
    if not isinstance(request_data,dict):
        return failure('请求体应为 JSON 对象')
    fields=set(request_data)
    if fields-{'capacity','strategy','records','as_of','retest_quota'}:
        return failure('包含不支持的字段')
    try:
        stock,method=seating(request_data.get('capacity',12),request_data.get('strategy','balanced'))
        quota=retest_seating(request_data.get('retest_quota',DEFAULT_RETEST_QUOTA))
        if 'records' in fields:
            return execute(request_data['records'],stock,method,as_of=request_data.get('as_of',96),retest_quota=quota)
        if 'as_of' in fields:
            raise ValueError('调整截止日时需一并提交单据')
        return CACHE(stock,method,quota)
    except ValueError as invalid:
        return failure(str(invalid))


@routes.route('/api/hingepack/stages/<stage>')
def phase(stage):
    known=dict((entry[0],i) for i,entry in enumerate(MODULES))
    if stage not in known:
        return failure('此处置阶段尚未登记',404,'UNKNOWN_STAGE')
    try:
        number=request.args.get('capacity','12')
        if not number.isascii() or not number.isdecimal() or len(number)>2:
            raise ValueError('复核额度写法不正确')
        quota=request.args.get('retest_quota',str(DEFAULT_RETEST_QUOTA))
        if not quota.isascii() or not quota.isdecimal() or len(quota)>2:
            raise ValueError('复测额度写法不正确')
        result=CACHE(*seating(int(number),request.args.get('strategy','balanced')),retest_seating(int(quota)))
    except ValueError as invalid:
        return failure(str(invalid))
    return dict(result['sections'][known[stage]],run_id=result['run_id'])


def make_app():
    configured=Flask(__name__,static_folder='web/static',template_folder='web/templates')
    configured.config.update(MAX_CONTENT_LENGTH=1_500_000)
    configured.json.sort_keys=False
    configured.register_blueprint(routes)
    configured.register_error_handler(RequestEntityTooLarge,lambda _:failure('导入批次超过 1.5 MB',413,'PAYLOAD_TOO_LARGE'))
    return configured


app=make_app()


def main():
    parser=ArgumentParser(prog='hingepack')
    commands=parser.add_subparsers(required=True,dest='operation')
    web=commands.add_parser('serve')
    web.add_argument('--port',type=int,default=8000)
    local=commands.add_parser('evaluate')
    local.add_argument('--capacity',type=int,default=12)
    local.add_argument('--strategy',choices=('balanced','focus'),default='balanced')
    local.add_argument('--retest-quota',type=int,default=DEFAULT_RETEST_QUOTA)
    local.add_argument('--input',type=Path)
    local.add_argument('--output',type=Path)
    action=parser.parse_args()
    if action.operation=='serve':
        from waitress import serve
        CACHE()
        serve(app,listen=f'0.0.0.0:{action.port}',threads=4)
    else:
        try:
            limits=seating(action.capacity,action.strategy)
            quota=retest_seating(action.retest_quota)
            if action.input is not None:
                batch=open_fixture(action.input)
                result=execute(batch['records'],*limits,as_of=batch.get('as_of',96),retest_quota=quota)
            else:
                result=CACHE(*limits,quota)
            text=json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2)+'\n'
            if action.output is not None:
                action.output.write_text(text,encoding='utf-8')
            else:
                print(text,end='')
        except (ValueError,OSError) as failure:
            parser.error(str(failure))


if __name__=='__main__':
    main()
