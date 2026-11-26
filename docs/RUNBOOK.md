# SEAL STATION运行手册

更换班次或复算派单时使用。先确认 `/health` 返回 `ok`，再检查以下入口和凭证中的 `run_id`。

| 文档或路由 | 用途 |
|---|---|
| `sample_data/packing_plans_sample.json` | 同时提供拟合、校准、回放和当班的样例 |
| `GET /api/hingepack/overview` | 默认额度和样例处置 |
| `POST /api/hingepack/run` | 用 `capacity` 和 `strategy` 调整派单，也可同时提供 `records` 与 `as_of`；`retest_quota` 调整复测额度 |
| `GET /api/hingepack/stages/<环节>` | 样例的分环节核对，可传相同额度、策略 |

导入 JSON 对象时 `records` 为 1–2500 条单据，`as_of` 为整数工日；默认第 96 日。额度接受 1–60，策略接受 `balanced` 或 `focus`，复测额度 `retest_quota` 接受 0–60（默认 6）。入站异常保留于第一环节。整批缺少成熟窗口时响应 422 并给出原因。

复测工单结果在 `sections[6].retest_rows`：`对账` 给出复测额度、已排工位和剩余工位；`工单` 逐张列出所选项目、置换读数、原风险、复测风险、降分与排入后的剩余工位；`人工核对`、`越界组合`、`候补`、`待复测` 保留未排原因。试算不改动原派单，`rows` 中原派单的处置和工位保持不变，只多出 `retest` 字段供核对。

```sh
docker compose exec -T app python -m hingepack.entry evaluate --input sample_data/packing_plans_sample.json --capacity 9 --retest-quota 4
```

在网页筛选单号、作业区或原因，点击结果中的单号查看完整字段与处置证据。下载 JSON 可检视结果、对照原始资料摘要和模型特征版本。
