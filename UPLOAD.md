# 星云捏捏 · 抖音小站上传说明
1. 压缩包 `douyin-nebula-gel.zip` 根目录直接包含单文件 `index.html`，零外部图片/音频/字体/CDN，断网可玩。
2. 登录抖音小站创作者平台（`creator.douyin.com/doubridge`），新建互动作品并选择 H5 单包上传。
3. 上传 `douyin-nebula-gel.zip`，按竖屏 `9:16` 预览，确认首屏星云凝胶可拖动且无滚动条/白边。
4. 平台原生能力已统一封装在 `index.html` 内的 `Platform` 对象，搜索 `TODO(Doubridge SDK)` 即可按官方 SDK 文档替换桥接调用：
   - `Platform.vibrate`（震动）、`Platform.copy`（复制）、`Platform.share`（分享）
   - `Platform.storage`（本地存档）、`Platform.safeArea`（安全区）、`Platform.lifecycle`（前后台暂停）
5. 若未接入官方 SDK，当前代码会自动降级至 `window.tt` 探测 → Web 标准 API → 手动长按复制/静默兜底。
6. 支持通过 URL 参数 `?target=分数` 发起好友挑战（不带参数则自动对标历史最高分）。
7. 发布前请在抖音 App 真机重点核验：标题栏/手势条避让、手势防透传、震动分级、切后台暂停与 WebAudio 外放音量。
