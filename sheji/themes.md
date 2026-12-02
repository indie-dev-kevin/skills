# 起步主题

第 3 步出方向时的**起点**，不是成品：挑一套接近的，再按甲方品牌和方向调整。甲方有品牌色就从品牌色推（主色不够深时，按钮用加深一档的颜色，保证白字对比度 ≥ 4.5:1）。

下面的对比度都是 2026-11-24 算过的（对白底）。新增主题也要算过再写进来。

| 主题 | 适合 | 主色（白字对比） | 气质 |
|---|---|---|---|
| A 商务蓝 | 政企、B 端后台、项目管理、办公 | `#1D4ED8`（6.7） | 稳、可信、信息密 |
| B 清新绿 | 农业、健康、环保、校园 | `#0F766E`（5.5） | 自然、干净、安心 |
| C 暖橙 | 餐饮、门店、零售、会员 | `#C2410C`（5.2） | 热情、有食欲、促行动 |
| D 墨黑 | 高端服务、写真摄影、品牌站、设计感强的工具 | `#18181B`（17.7），点缀 `#B45309`（5.0） | 克制、高级、留白多 |

注意：`#EA580C` 这类亮橙上的白字只有 3.6，不能当按钮底色；亮色只做点缀和大面积背景。

## 共用的中性色与状态色

| 用途 | 值 | 对比（白底） |
|---|---|---|
| 主文字 | `#18181B` | 17.7 |
| 次文字 | `#52525B` | 7.7 |
| 弱文字（说明、占位） | `#71717A` | 4.8 |
| 边框 / 分隔线 | `#E4E4E7` | — |
| 页面底色（后台、小程序） | `#F7F8FA` | — |
| 卡片底 | `#FFFFFF` | — |
| 成功 | `#15803D` | 5.0 |
| 警告 | `#B45309` | 5.0 |
| 错误 | `#DC2626` | 4.8 |

## 落到代码

**后台（RuoYi-Vue-Plus · plus-ui）**

```ts
// src/settings.ts
theme: '#1D4ED8',          // 换成所选主题主色（运行时生成 --el-color-primary 系列）
sideTheme: 'theme-light',  // 或 theme-dark
```

```scss
// src/assets/styles/tokens/_sass-vars.scss
$color-primary: #1D4ED8; $color-success: #15803D; $color-warning: #B45309; $color-danger: #DC2626;
// _theme.scss 里调 --tableHeaderBg、--menuHover、--app-radius-base（圆角）
```

**小程序（uview-plus，`uni.scss`）**

```scss
$u-primary: #C2410C;   // 换成所选主题主色
$u-success: #15803D; $u-warning: #B45309; $u-error: #DC2626;
$u-main-color: #18181B; $u-content-color: #52525B; $u-tips-color: #71717A;
$u-border-color: #E4E4E7; $u-bg-color: #F7F8FA;
```

用 wot-design-uni 时改 `wd-config-provider` 的 `themeVars`（`colorTheme` 等），变量名以所装版本的文档为准。

## 圆角与阴影的三档

方向之间拉开差异时用：

| 档 | 圆角 | 阴影 | 感觉 |
|---|---|---|---|
| 利落 | 2–4px | 无，靠边框分层 | 专业、信息密（适合 A、D） |
| 适中 | 6–8px | 很轻（`0 1px 2px rgba(0,0,0,.06)`） | 通用 |
| 柔和 | 12–16px | 轻 + 大卡片 | 亲和、C 端（适合 B、C） |
