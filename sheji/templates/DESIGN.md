---
# <项目名> 设计规范 —— 机器可读部分。数值改这里，正文只解释怎么用。
version: 1
updated: <YYYY-MM-DD>
approved_by: <用户 / 甲方，原话见文末决定记录；未确认写 pending>
platforms:
  miniprogram: { stack: uni-app, ui: uview-plus, ui_version: "<锁定版本>", design_width: 375 }
  admin: { stack: ruoyi-vue-plus, ui: element-plus, plus_ui_version: "<锁定版本>", design_width: 1440 }
colors:
  primary: "#1D4ED8"
  primary-hover: "<>"
  text: "#18181B"
  text-secondary: "#52525B"
  text-tertiary: "#71717A"
  border: "#E4E4E7"
  bg-page: "#F7F8FA"
  bg-card: "#FFFFFF"
  success: "#15803D"
  warning: "#B45309"
  error: "#DC2626"
typography:
  font-family: "-apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif"
  miniprogram:   # px（rpx = px × 2）
    title-lg: { size: 22, line: 30, weight: 600 }
    title: { size: 17, line: 24, weight: 600 }
    body: { size: 15, line: 22, weight: 400 }
    caption: { size: 13, line: 18, weight: 400 }
  admin:
    page-title: { size: 20, line: 28, weight: 600 }
    card-title: { size: 16, line: 24, weight: 600 }
    body: { size: 14, line: 22, weight: 400 }
    caption: { size: 12, line: 20, weight: 400 }
spacing: [4, 8, 12, 16, 24, 32]
radius: { control: 6, card: 8, sheet: 12 }
shadow: { card: "0 1px 2px rgba(0,0,0,.06)" }
---

# <项目名> 设计规范

做 UI 的任务开工先读这一页。数值只看上面的文件头；这里写规则。

## 方向一句话

<例：门店预约小程序——像一张清楚的价目表：信息直给，暖橙只用在要行动的地方，照片用门店实拍。>
签名元素（改版时不能丢）：<2–4 个，例：价格大号等宽数字、顶部门店卡、底部单一主按钮>

## 层级

同一屏只留一个主角。按角色和状态决定它是谁，再排主动作。退回时把意见放在内容主列，靠近待改字段。关键报错贴着相关对象，主按钮放在视线顺下来能找到的位置。

按端填这四档。字号、字重和颜色引用文件头的值，写清线用在哪里。

| 层级 | 用在哪里 | 字号 / 字重 | 颜色 | 线 |
|---|---|---|---|---|
| 主角 | <首屏的任务焦点，如退回意见> | <字号 / 字重> | <文字和底色> | <有无；用哪条边> |
| 次要 | <主动作、紧随主角的关键信息> | <字号 / 字重> | <普通文字、按钮或状态色> | <有无；用哪条边> |
| 普通 | <字段、正文、表格数据> | <字号 / 字重> | <正文色> | <输入框和表格何处需要线> |
| 辅助 | <单位、注释、时间或次要状态> | <字号 / 字重> | <辅助文字色> | <有无；何处用留白分组> |

补一张真实状态参照：<页面、状态、视口、截图路径>。在图上核对最重要的信息和主按钮，字号、字重、颜色和位置要与普通字段拉开。

## 组件与主题

- 小程序：<库 + 版本>，主题变量在 `uni.scss`；<自定义导航栏：是 / 否，哪些页>
- 后台：RuoYi-Vue-Plus plus-ui <版本>，主题只改 `settings.ts` 和 `styles/tokens/`；生成页保持原样，只列出改过的关键页
- 图标：<图标库 / 来源>；图片：<实拍 / 插画 / 甲方提供>，大图走 <CDN / 云存储>

## 页面规则

| 页面类型 | 规则 | 高保真参照 |
|---|---|---|
| 列表 | <例：筛选一行 4 个，其余展开；表格 middle 密度> | `pages/<x>.html` |
| 详情 | <抽屉 720 / 独立页> | |
| 表单 | <标签位置、校验时机、保存按钮位置> | |
| 弹层 | <底部弹出 / 居中，用于什么> | |

## 状态与文案

- 无权限：<隐藏 / 禁用 + 提示>（全站统一）
- 空状态、失败、处理中的写法：<各给一句本项目的真实文案>
- 口吻：<例：称"您"；动词开头；不用感叹号>

## 不要的做法

- <例：不用渐变按钮；不在列表卡片里放 3 个以上按钮；不用 emoji 当图标>

## 决定记录

| 日期 | 谁 | 决定 / 原话 | 影响 |
|---|---|---|---|
| <YYYY-MM-DD> | <谁> | <选方向 B，"配色再暖一点"> | <colors.primary 改为 …> |
