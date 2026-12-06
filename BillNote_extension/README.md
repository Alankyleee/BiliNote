# BiliNote 浏览器插件

把 BiliNote 的"视频链接 → Markdown 笔记"能力下沉到浏览器插件。当前为 P1 MVP（仅工具栏 popup）。

## 当前状态（P1 MVP）

- ✅ 工具栏图标 popup：自动读当前 tab URL，识别支持平台，触发笔记生成
- ✅ 设置页：后端地址、供应商/模型、画质、截图/跳转/风格默认值
- ✅ 任务进度可视化、Markdown 渲染、复制 / 下载 .md
- ✅ chrome.storage.local 持久化设置和最近 30 个任务
- ⏳ P2：视频页悬浮按钮 + 右键菜单 + 浏览器 cookie 直通
- ⏳ P3：side panel + 思维导图（markmap）
- ⏳ P4：RAG 问答

## 开发

依赖：node 20+ / pnpm 9+

```bash
cd BillNote_extension
pnpm install
pnpm dev      # watch 模式，产物输出到 ./extension/
```

加载到 Chrome：

1. `chrome://extensions/` → 打开右上"开发者模式"
2. 点"加载已解压的扩展程序"，选 `BillNote_extension/extension/` 目录
3. 启动后端：`cd backend && python main.py`（默认 8483）
4. 浏览器开任意支持的视频页（B 站 / YouTube / 抖音 / 快手），点工具栏 BiliNote 图标
5. 首次使用先打开"设置"，填后端地址 → 选供应商 + 模型

## 后端要求

后端 `backend/main.py` 的 CORS 白名单已通过 regex 兼容 `chrome-extension://`、`moz-extension://` 与本地 web。无需新增任何 backend endpoint。

## 构建发布

```bash
pnpm build         # 产物 → ./extension/
pnpm pack:zip      # 打包 → ./extension.zip （上传 Chrome Web Store）
pnpm pack:crx      # 打包 → ./extension.crx
pnpm pack:xpi      # 打包 → ./extension.xpi （Firefox）
```

## 与桌面端的关系

桌面 web 端（`BillNote_frontend/`）继续负责：供应商/模型管理、转写器配置、笔记历史。
插件**不**复刻这些管理界面，仅消费已配置好的供应商。

## 致谢

骨架基于 [vitesse-webext](https://github.com/antfu-collective/vitesse-webext)（Antfu）。

## YouTube 零配置浏览器模式（免 Cookie 管理）

需要同时使用本仓库的后端与浏览器扩展。构建后，在 Chrome 的 `chrome://extensions` 启用开发者模式，加载本目录下的 `extension/`。在扩展设置页填好 BiliNote 地址并选择默认供应商与模型。

1. 打开并登录你的 BiliNote 站点（如使用 Cloudflare Access 保护，保持一个已登录的 BiliNote 标签页打开即可）。
2. 在 Chrome 中正常登录 YouTube（登录态完全由 Chrome 管理，YouTube Cookie **不会**发送或保存到后端服务器，也无需手动导出/刷新 Cookie）。
3. 在任意 YouTube 视频页（支持 `watch` / `shorts` / `live` / `youtu.be`）点击悬浮按钮 **BiliNote**、点扩展图标或右键视频链接触发总结。

扩展会使用你的浏览器登录态自动读取视频字幕（优先调用 YouTube 字幕轨，受限时自动回退到页面文字稿面板）、标题、作者、简介、标签以及 Storyboard 精灵图地址，后端无需调用 `yt-dlp` 即可完整支持：
- Markdown 结构化笔记与多种笔记风格
- 目录（TOC）、AI 总结、原片时间戳跳转
- 原片截图（基于 YouTube Storyboard 裁切）与多模态视频理解（Storyboard 抽帧拼图）
- 思维导图与基于 RAG 的 AI 问答

如果遇到无任何字幕的纯音乐/无声视频，可通过 BiliNote 现有的**本地视频**入口上传媒体文件处理。
