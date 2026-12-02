# iPhone 原生（SwiftUI）硬约束

设计稿要能直接用 SwiftUI 标准能力做出来。**开工时以项目的 iOS 部署版本和 Xcode 版本为准，有出入就改这页。**

## 尺寸与视口

- 设计基准用项目真机或 QA 模拟器的点尺寸：iPhone 17 Pro 是 **402 × 874 pt**（截图 1206 宽 = 3x）。走查再看 **375（SE / mini）** 和 **440（Pro Max）**。
- 顶部状态栏 + 灵动岛约占 54–62 pt，底部 Home 指示条区 34 pt。底部固定主按钮放在安全区上方。
- 点击区 ≥ **44 × 44 pt**；主按钮高 50–56 pt。

## 字体

- 只用系统字体：SF Pro / SF Pro Rounded / SF Mono / New York，中文自动回落到**苹方**。不额外打包字体。
- **苹方最粗只到 Semibold（600）**。中文写「特粗」「Heavy」在真机上也只是 600；要靠更粗的效果，只能让数字和拉丁字母用 SF Pro Heavy/Black，中文别指望。HTML 稿里中文字重别超过 600，不然稿子比真机好看。
- 跟随动态字体（`@ScaledMetric` 或 `.font(.system(size:, relativeTo:))`）。稿子按默认字号画，最大辅助字号下不能挤坏关键行。
- 时长、计时、计数用等宽数字（`.monospacedDigit()`）；时码可用 SF Mono。

## 能做和要小心的效果

| 效果 | SwiftUI 做法 | 注意 |
|---|---|---|
| 手绘线、圈、下划线 | `Path` + 圆角描边，可预先写死几条曲线 | 不要用位图；跟文字宽度走的线要用 `GeometryReader` 或 `overlay` 量宽 |
| 网格纸、斜纹 | `Canvas` 或重复 `Path` | 列表滚动时放在背景层，别每行重画 |
| 荧光笔底 | `AttributedString` 的 `backgroundColor` 或 `Text` 叠底 | 多行文字的逐行底色用 `AttributedString`，不要用整块背景 |
| 毛玻璃 | `.ultraThinMaterial` / iOS 26 Liquid Glass | 盖在视频上的控件才用；正文区不用 |
| 比例分段条 | `HStack` + `frame(maxWidth:)` 按比例或 `layoutPriority` | 段太窄放不下字时只留色块，字放到下方 |

## 系统习惯

- 导航用 `NavigationStack`：返回在左上，单一更多菜单（`…`）在右上。层级尽量两层。
- 弹层优先底部 sheet（`.presentationDetents`），短确认用 `confirmationDialog`。
- 系统开启「减少动态效果」时直接出现，不做位移动画。
- 深浅色：设计稿要说明是只做一种（固定 `preferredColorScheme`），还是两种都做。只做一种时写明理由。
- 相机界面：控件放在取景上方用半透明底；红色只表示正在录。

## 检查（第 6 步自检时过）

- [ ] 用的是项目真机 / 模拟器的点尺寸，状态栏、灵动岛、Home 指示条位置对
- [ ] 中文字重 ≤ 600；需要更粗的只出现在数字和拉丁字母上
- [ ] 点击区 ≥ 44 pt；底部主按钮在安全区上方
- [ ] 所有装饰都能用 Path / Canvas / 系统材质做出来，没有位图依赖
- [ ] 375 宽下最长的一行和按钮组不挤坏
- [ ] 写明深色 / 浅色策略
