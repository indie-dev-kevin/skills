# 新版问题台账

载体仍为 waves/state.json。issue 字段：id、phase、ticket、root_cause（稳定根因指纹）、severity、level、type、title、detail、status。

状态 open → 独立 QA 复验通过后 resolved；接受风险单列 accepted 并记录 by/note，不能当已修。复发沿用 root_cause、增加 reopened，不靠换标题重置计数。

`issue add --phase D --ticket T --severity S1 --level L2 --type arch --root-cause sample.verify.request-order --title ... --detail ...`

实现方修复后用 `issue repair --id N --note <修复与局部验证> --evidence <日志>`；这一步不关闭问题。qa merge 校验本阶段未决 S0/S1 不得漏列；set 正式结果时按 retests 关闭。

`issue accept-risk --id N --by <已明确授权的人> --note <具体接受依据>` 只记录风险，不能伪装修复，也不能将未完成检查变成 PASS。阶段有残留时须完整 QA 后按独立 risk_accepted 状态记录，原 FAIL 保留。

用 `fixes: [12, 15]` 在修复票上挂已入账的问题编号。票 done 后，问题的 `created_at` 须早于票进入 done 的时间。所属阶段通过 QA 时，符合该条件且本轮未再报同一根因的 open S2/S3 自动变为 resolved，记录修复票、阶段和 QA 报告。

`issue defer --id N --note <至少 10 字的具体理由>` 将 S2/S3 标为 deferred 并记下决策。`issue list` 用 ⏸ 显示暂缓项。

默认 S2/S3 不阻塞。启用 `qa.s2_triage: true` 时，阶段 QA 通过前须逐条将 open S2 挂修复票、记名接受或写理由暂缓，`all_done` 列出全项目剩余未分类的 S2。通过的 QA 中仍报同一 S2/S3 时，保留已有的接受或暂缓决定。harness 改进建议封顶 S2。工具导致未执行检查时，级的 execution 必须为 error/blocked，不能靠封顶获得放行。
