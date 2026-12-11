# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| POST | /v1/work-open | order_id；按开单高水位冻结当班催办清单 |
| POST | /v1/work-claim | order_id、page_token；幂等领单，每页最多 6 份电话 |
| POST | /v1/work-confirm | order_id、document_id；登记换号函回拨确认 |
| GET | /v1/work-handoff | order_id；按当前名册代次出具交班清单 |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

## 催办工单

`work-open` 冻结开单时刻的变更高水位与当前名册代次：开单后才到达的申请不进本班，留给下一班。
未入册且未撤回的站点生成 `reminder` 待办；撤回申请只留 `withdrawal` 记录，不可认领、不占电话名额；
已入册站点的更高 sequence 草稿（如换号函）生成 `verification` 待办。

待办状态按读取时的在册名册代次实时判定，重发名册本身不会关闭催办：

- `reminder`：名册仍未收录时为 `open`，正式入册后转 `registered`，后续撤回转 `withdrawn`。
- `verification`：名册尚未吸收新草稿时为 `pending`（需回拨），名册生效后转 `effective`；
  也可用 `work-confirm` 逐家登记 `confirmed`。两种关闭方式都让该待办退出待拨列表。

`work-claim` 的 `page_token` 按联络员幂等：同一令牌重放返回同一批电话，翻页中断恢复不会重复派话；
不同联络员复用同一令牌返回 409。`work-handoff` 盖当前名册代次章，
`pending_callbacks` 即接班那轮需要回拨的份数，领班据此决定把核对留给哪一班。
