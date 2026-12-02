# 管理后台（RuoYi-Vue-Plus · plus-ui）硬约束

后台默认直接用 **RuoYi-Vue-Plus 5.x** 的前端 **plus-ui**（Vue 3 + Element Plus + vxe-table + ECharts）。官网、营销站等其他 Web 前端用 React，不在这页。版本是 2026-11-24 查 GitHub `JavaLionLi/plus-ui` 得到的，**开工时以项目锁定版本为准，有出入就改这页**。

| 依赖 | 版本（plus-ui 6.1.0） |
|---|---|
| vue | 3.5 |
| element-plus | 2.14 |
| vxe-table | 4.23 |
| echarts | 6.1 |

## 最重要的一条：增删改查页不重新设计

若依的大部分列表 / 表单页由**代码生成器**出（搜索区 + 工具栏 + 表格 + 分页 + 弹窗表单）。设计工作集中在：

1. **主题**：主色、侧栏深浅、圆角、登录页、logo——改一次全站生效；
2. **少数关键页**：首页看板、核心业务的工作台 / 审批页 / 复杂详情、大屏（如有）；
3. **生成页的统一规则**：哪些列、搜索条件放几个、弹窗还是抽屉、状态用什么颜色的标签。

生成出来的标准页保持若依原样式，只按 DESIGN.md 的规则调列和字段。重做标准页的成本高，甲方也看不出差别。

## 主题怎么改

- `src/settings.ts`：`theme`（主色，默认 `#409EFF`）、`sideTheme`（`theme-dark` / `theme-light`）、`navType`、`tagsView`、`sidebarLogo` 等布局开关。
- `src/assets/styles/tokens/`：`_sass-vars.scss`（`$color-primary` 等）、`_theme.scss` / `_theme-dark.scss`（侧栏、顶栏、表头的 CSS 变量，`--app-radius-base` 圆角）。
- Element Plus 组件颜色走 `--el-color-primary` 系列变量，不写选择器去覆盖单个组件。
- 注意：默认主色 `#409EFF` 上的白字对比度只有约 3:1，**按钮白字不达标**。主色要深一档（例如 `themes.md` 的 `#1D4ED8`），或接受并在 DESIGN.md 写明。

## 尺寸

- 主设计宽 **1440**，保证 **1280 / 1024** 能用（侧栏收起、表格横滚、搜索区换行不乱）。
- 侧栏展开约 200px，收起 54–64px；顶栏 50px；标签页栏约 34px。
- Element Plus 断点：768 / 992 / 1200 / 1920。
- 字号：正文 14px；页面标题 18–20px；辅助 12px。数字列用等宽数字（`font-variant-numeric: tabular-nums`），金额右对齐。
- 控件高度：small 24 / default 32 / large 40。若依默认整体尺寸可在布局设置里切，全站一致。
- 表格：表头底色 `--tableHeaderBg`；行高统一，单元格不换多行（`show-overflow-tooltip`）。大数据量、可编辑表格用 vxe-table。

## 常用页面打法

- **列表页**（生成器默认）：搜索区（常用 3–4 个条件，可折叠 `showSearch`）→ 工具栏（新增 / 修改 / 删除 / 导出 + 右侧刷新、显隐列）→ 表格 → 分页。返回时保留查询条件和页码。
- **新增 / 编辑**：字段 ≤ 10 用弹窗（生成器默认）；更多字段或带子表用独立页 / 抽屉，分组卡片，底部固定保存。
- **审批**：RuoYi-Vue-Plus 集成了 WarmFlow 工作流，待办 / 已办 / 审批详情优先用它自带页面，只调主题和表单。
- **首页看板**：4–6 个指标卡 + 趋势图（ECharts）+ 待办列表。指标算法以 PRD 的统计口径为准。
- 危险操作用 `ElMessageBox.confirm`，写清后果（"将删除 12 条订单，无法恢复"）。

## 检查（第 6 步自检时过）

- [ ] 标准增删改查页没有被重新设计，只调了列、字段和规则
- [ ] 主色上的白字对比度 ≥ 4.5:1（或已在 DESIGN.md 说明例外）
- [ ] 1024 宽能用：侧栏可收起，表格横滚
- [ ] 列表有空数据、无结果、加载中、加载失败四种状态
- [ ] 状态标签颜色全站统一（写进 DESIGN.md，用字典的 `listClass`）
- [ ] 无权限按钮的处理全站统一（若依 `v-hasPermi` 默认隐藏）
- [ ] 主题只改 settings.ts 和 tokens，不逐个覆盖组件样式
