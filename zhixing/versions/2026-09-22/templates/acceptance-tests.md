# 调度者写验收测试（并行模式的 write_tests）

出题的是调度者，写代码的是 executor。测试写好、确认是红的、锁定以后，executor 只能让它通过，不能改它。

## 输入

- 票面 `tickets/<id>/prompt.md`：`req_refs`、`blueprint_refs`、`accept`（name / form / counterfeit）
- `doc/prd.md` 中这些 REQ 的验收句"当 … 时，系统应 …"（编号如 `REQ-WMS-012.a`）
- 蓝图锚对应的字段、状态、接口、口径（`authority/`、`decisions-current.md`）
- 有 UI：`doc/design/DESIGN.md` 与对应 `pages/*.html`

## 规则

1. **一句验收句至少一条测试**。测试名以句子编号开头：`REQ-WMS-012.a 提交后列表出现新单`。
2. 票面每条 `accept` 的 `run` 指向这里的测试。`accept[].test` 写 `<文件>::<测试名>`，方便复查。
3. 断言结果，不断言过程：查返回体字段、查库、刷新页面后看到的内容。只断 HTTP 200、只断元素存在、只断"没报错"，都不算。
4. 每条 `counterfeit` 都要被某条测试覆盖：把实现改成 counterfeit 说的样子时，测试必须失败。
   阶段 QA 的 full 轮会抽 2–3 条高风险断言，在独立副本上实际改坏实现并运行对应测试。
5. 数据用项目真实种子数据；不在测试里自己 INSERT 数据再查回来自证（DATA 类）。状态机要测非法转移被拒（STATE 类）。
6. 测试不依赖执行顺序和其他票的测试；需要的前置数据在测试里通过真实接口或种子准备。
7. 测试文件只放在 `<accept_root>/<id>/`；共享的测试工具放 `<accept_root>/_lib/`，改它等于改所有票的测试，只在 integration 上由调度者改。

## 按端选形态

| 端 | 怎么写 | 跑法（写进 accept.run） |
|---|---|---|
| 后端 / 接口 | 真实 HTTP 调用 + 查库核对 | `pytest <accept_root>/<id>/ -q` 或项目的测试框架 |
| 后台（RuoYi plus-ui 等 Web） | Playwright：从登录页进入，点真实菜单，填表提交，刷新后核对；同时检查请求 | `npx playwright test <accept_root>/<id>/` |
| 小程序（uni-app） | 先在 H5 产物上用 Playwright 跑；登录、支付、订阅消息等平台能力再用 `miniprogram-automator` 驱动微信开发者工具 | `node <accept_root>/<id>/run.mjs` |
| iOS | XCTest 单测核对数据和状态。XCUITest 从 App 的真实入口进入，完成操作并断言结果，必要时读取 App 容器里的数据核对 | `xcodebuild test -scheme <Scheme> -destination 'platform=iOS Simulator,name=<机型>' -only-testing:<Target>/<类>` |
| 数据口径 | SQL 对账：账面累计 = 实际快照，断在种子数据上 | `psql ... -f <accept_root>/<id>/reconcile.sql` 并检查结果 |

E2E（`form: E2E`）的 runner 必须按 `xuqiu/templates/e2e-accept.md` 输出结果 JSON（status / assertions / entry / action / outcome / evidence）。

## 确认是红的，再锁定

```bash
git -C <root> add <accept_root>/<id> && git -C <root> commit -m "<id>: acceptance tests"
"$PY" "$Z/workflow.py" --ws <ws> stamp --environment <env> --artifact <产物> --probe '<实例版本探测>' --out <m>
"$PY" "$Z/workflow.py" --ws <ws> accept --ticket <id> --environment <env> --artifact-manifest <m> --expect-red
"$PY" "$Z/task_state.py" --ws <ws> tests lock --ticket <id> --red-json <上一步的 red_json>
```

- `status: red`：每条都失败了。**再看一眼日志**，确认是断言失败（功能不存在），不是环境没起来、路径写错、语法错误。环境问题造成的红不算，修好再跑。
- `status: not_red`：`green` 里列出的测试在没有实现时就通过了，说明它测不出东西。重写。
- 依赖上游票的测试，在上游合并之后再跑红灯检查（调度器保证这一点：只有依赖已合并的票才会出现在 `write_tests`）。

## 什么时候可以改已锁定的测试

只有调度者在 integration 上改，而且只在两种情况下：测试本身写错了（与 PRD 不符）；或者规格变了（走 `blueprint_changed` → `sync`，票变 `stale`，重写、重新跑红灯、重新锁定）。第一种情况改完执行 `task_state.py tests lock --ticket <id> --relock --note '<哪里与 PRD 不符，至少 20 字>'`，脚本会留下记录；不 relock，`set done` 会因测试哈希不符被拒。
