# 星云捏捏 · Nebula Gel

一款竖屏单文件 H5 封蜡解压小游戏，采用 **Blender 5.3 真实 3D PBR 烘焙材质** + **Voronoi 脆蜡破裂物理** + **预烘焙 PCM WebAudio ASMR 音效**，内置 **6 关闯关模式**、**动态手势新手教程**、**18 连击星辉无敌冲刺**、**手机性能自适应** 与 **Cloudflare Durable Objects 线上实时 1v1 对战**。

> **在线直接开玩（支持跨网 / 4G / 5G 实时 1v1 对战）**：  
> https://nebula-gel-pvp.daiyupeng5.workers.dev/

![Blender 5.3 3D PBR Skins](./blender-assets/skins_preview_grid.png)

## 核心特性

- **单文件离线可玩**：全游戏打包为单个 [index.html](./index.html)（含内联 WebP 3D 材质图集与合成音频，零外部 CDN 依赖），同时提供抖音小站上传包 [douyin-nebula-gel.zip](./douyin-nebula-gel.zip)。
- **Blender 5.3 真实建模皮肤（14 款）**：主场景 [nebula_gel_skins.blend](./blender-assets/nebula_gel_skins.blend) + 无头渲染脚本 [build_skins_blender.py](./blender-assets/build_skins_blender.py)，含月光琉璃、樱雾凝胶、深海蓝晶、琥珀流金、极光翡翠、暮光紫晶、熔岩黑曜、虹彩星尘，以及 v5 新增抹茶奶霜、草莓牛乳、赛博霓虹、青花瓷釉、星河欧泊、皇家鎏金黑绒（第 6 关通关解锁）。
- **线上实时 1v1 对战（45s）**：
  - 支持 **快速匹配**、**创建好友房间（4 位房号 + `?room=CODE` 邀请链接）**、**房号加入**
  - 服务器下发统一时间戳，双端 **3-2-1 → 开捏！** 同步开战
  - 画面中央只显示自己的捏捏，左侧双轨进度条实时呈现对手分数与狂热状态
  - 博弈 **冰封压制** 可冻结真人对手 `3.5s`（得分 `0.5×` 并亮出四周寒霜光效）；碎整层脆壳可震击对手减速 `1.5s`
  - 结算支持一键 **线上复仇** 再次同步开局
- **模式大厅**：
  - **闯关模式（6 关）**：目标分与时长递增（`40s–55s`），通关第 6 关解锁专属「皇家鎏金黑绒」
  - **对战模式**：线上实时 1v1 / 人机 1v1 练习 / 单人冲榜
  - **动态手势新手教程**：4 步实时光圈手势引导（轻点碎蜡 → 滑动揉捏/蓄力爆破 → 绕开烫蜡抢稀有蜡 → 18 连击无敌破烫）
- **高爽感数值与博弈**：
  - **6 种脆蜡稀有度**：普通脆蜡 `1.0×` / 高光晶斑 `1.8×` / 冰晶星蜡 `2.6×` / 焦糖金壳 `3.5×` / 虹彩秘蜡 `5.0×` / 星核超新星 `8.0×`
  - **低暴击率高爆伤**：基础暴击率 `6.5%`（16 连非暴保底），暴击伤害 **`3.8×`**（狂热/无敌下 **`4.5×`**）
  - **更痛的烫蜡惩罚**：误触红色烫蜡扣除 `12%` 当前分（最低 `3,500`、最高 `45,000`），中断连击并附带 `0.65s` 灼伤减速
  - **星辉无敌状态（前向 + 后向双缓冲阈值）**：
    - `14–17` 连击提前亮起 **无敌蓄能预警**
    - `18` 连击触发 `6.5s` **星辉无敌**（`1.35×` 额外倍率，碰烫蜡**不扣分反奖 `+5,000`**）
    - 剩余 `1.6s` 触发琥珀脉冲 **结束预警**，结束后保留 `1.0s` **余盾护体**（合计 `2.6s` 充足反应窗口）
- **手机性能兼容与防误触**：
  - `自动 / 极致 / 均衡 / 流畅` 四档画质，根据硬件配置自动匹配并附带 FPS 看门狗动态降级（自适应 DPR、粒子/碎片上限、毛玻璃开关）
  - `overscroll-behavior: none` + 全屏边缘手势保护（防止误触系统侧滑返回与底部上滑退出）+ 激战中声音按钮 `280ms` 防误触保护

## 目录结构

```text
.
├── index.html                        # 单文件竖屏 H5 成品（含内联 Blender 3D 图集）
├── douyin-nebula-gel.zip             # 抖音小站可直接上传的压缩包
├── UPLOAD.md                         # 抖音小站接入与上传说明
├── server-lan.mjs                    # 零依赖 Node.js 局域网 HTTP + WebSocket 1v1 服务端
├── cloudflare-worker/
│   ├── worker.js                     # Cloudflare Workers + SQLite Durable Object 服务端
│   └── wrangler.jsonc                # Wrangler 配置（含 observability 与 SQLite migration）
└── blender-assets/
    ├── nebula_gel_skins.blend        # Blender 5.3 主 3D 工程文件
    ├── build_skins_blender.py        # 14 款 PBR 材质自动建模与渲染脚本
    ├── pack_atlas.py                 # WebP 精灵图集打包脚本
    ├── skins_atlas.webp              # 打包后的 14×192×192 透明纹理图集
    ├── skins_preview_grid.png        # 皮肤总览预览图
    └── renders/                      # 14 张 256×256 RGBA 原始渲染图
```

## 本地运行（局域网同 Wi-Fi 联机）

```bash
node server-lan.mjs
```

默认监听 `http://0.0.0.0:8765`（同时提供 HTTP 页面与 `/ws` 实时 WebSocket 对战），同 Wi-Fi 手机打开 `http://<你的电脑局域网IP>:8765/` 即可联机开战。

## 重新生成 Blender 3D 皮肤

需要安装 Blender 5.x 与 Python Pillow：

```bash
blender --background --python blender-assets/build_skins_blender.py
python blender-assets/pack_atlas.py
```

## Cloudflare Workers 部署

详见 `cloudflare-worker/wrangler.jsonc`，部署时将 `index.html` 存入 Durable Object `meta:site` 或通过静态资产绑定提供即可。

## License

[MIT](./LICENSE) © XiaoCow666
