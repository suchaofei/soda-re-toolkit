# soda-re-toolkit

桌面音乐客户端（Electron + Bun 编译原生模块）的逆向分析与静态补丁工具链。

> **性质说明**：本仓库是个人学习研究的产物，用于分析 Electron 应用的打包结构、网络栈选型与客户端判定逻辑。
> 所有补丁均在**本地副本**上操作，附带完整备份与回滚。仅供研究与学习，请遵守软件许可协议与当地法律。

---

## 目录结构

```
soda-re-toolkit/
├─ tools/
│  ├─ patch_node.py         # 主进程 main.node 补丁器（XOR 0xFF 解码 + 等长替换）
│  ├─ patch_asar.py         # 渲染层 main.asar 补丁器（按 asar 头定位 + 等长替换）
│  ├─ patch_renderer.py     # 渲染层补丁定义集合（RV1~RV8）
│  ├─ patch_guard.py        # 补丁快照 / 漂移检测 / golden 恢复
│  ├─ guard.ps1             # 常驻守护（PowerShell，零依赖）
│  ├─ deploy_pure.ps1       # 纯 PowerShell 一键部署（不依赖 Python）
│  ├─ _make_oneclick.py     # 把 deploy_pure.ps1 封成单文件 bat
│  ├─ _make_installer.py    # 生成 7z 自解压安装包
│  ├─ grab_screen.py        # 纯标准库抓屏（ctypes + GDI，无第三方依赖）
│  └─ find_input.py         # 屏幕像素分析定位输入框（GUI 自动化辅助）
├─ docs/
│  └─ REVERSE_ENGINEERING_REPORT.md   # 完整逆向报告（结构 / 签名链 / 补丁表 / 实测记录）
└─ 汽水音乐一键部署.bat      # 单文件一键部署（内嵌 PowerShell，零依赖）
```

---

## 快速开始
交流群:870922919
### 方式一：单文件 bat（推荐）<img width="953" height="512" alt="image" src="https://github.com/user-attachments/assets/043266ba-3be5-4613-9d7d-7a669b3203fe" />


双击 `汽水音乐一键部署.bat` → UAC 点「是」→ 看到 `部署完成 node=… asar=…` 即成功。

它会自动：定位安装目录（常规路径 / 注册表 / 各盘符兜底）→ 退出进程 → 备份 `.orig` → 打补丁 → 逐项校验 → 生成 golden 快照 → 注册登录自启守护。

幂等，可反复运行；已打过会自动跳过。

### 方式二：手动（分步可控）

```bash
# 1. 退出应用，释放文件占用
taskkill /IM <进程名>.exe /F

# 2. 主进程补丁（先在副本上 dry-run 确认偏移）
python tools/patch_node.py --target "<安装目录>/app.asar.unpacked/main.node" --dry-run
python tools/patch_node.py --target "<安装目录>/app.asar.unpacked/main.node" --apply P1 P2 P3 P4 P7 P12 P13

# 3. 渲染层补丁
python tools/patch_asar.py --asar "<安装目录>/main.asar" --apply RV1 RV2 RV3 RV4 RV5 RV6 RV7 RV8

# 4. 校验
python tools/patch_node.py --target "<安装目录>/app.asar.unpacked/main.node" --verify
python tools/patch_asar.py --asar "<安装目录>/main.asar" --verify

# 5. 生成守护快照（关键：否则守护会把新补丁当更新覆盖回滚）
python tools/patch_guard.py snapshot
```

---

## 补丁清单

### 主进程 `main.node`（P1~P13）

`main.node` 是 Bun `build --compile` 产物，内嵌 JS 被 **XOR 0xFF 逐字节取反**。补丁流程：整文件异或还原 → 定位唯一串 → 等长替换 → 再异或写回，长度与所有偏移不变。

| ID | 作用 |
| --- | --- |
| P1 | 会员态 `isVip` 恒真 |
| P2 | 播放权益 `hasPlayEntitlement` 恒真 |
| P3 | 免广告 `isAdFree` 恒真 |
| P4 | 权益判定 `expire_time` 比对恒真（两处） |
| P7 | 跳过播放首帧栅栏 |
| P12 | 启动计数阈值调整 |
| P13 | `checkUpdate` 立即返回 false（禁用自动更新，防补丁被整包覆盖） |

> P0A / P0B 为早期「让中间人代理生效」的补丁，实测无效（业务流量走自研网络栈），已弃用。

### 渲染层 `main.asar`（RV1~RV8）

| ID | 作用 |
| --- | --- |
| RV1 | commerce 初始态全开（`isAdFree:!1` → `!0` 等） |
| RV2 | `checkQualityBenefit` 恒真（音质不弹开通框、所有码率可选） |
| RV3 | `checkPlayableIsPreview` 恒假（不按试听截断） |
| RV4 | `qualityLabelMap.theme` 恒 `regular`（去 SVIP 角标） |
| RV5 | 徽章判定恒假（不渲染金色 SVIP 徽章） |
| RV6 | 「SVIP 专属生效中」toast 恒假 |
| RV7 | 音效面板 `isSvip` computed 恒真（点音效不弹充值） |
| RV8 | `useUpsellItem` 恒返回 `undefined`（去掉面板顶部「1 元开通」横幅） |

---

## 防更新守护

应用自动更新会把补丁文件整包覆盖。两层防护：

1. **P13** 直接让 `checkUpdate` 返回 false；
2. **`patch_guard.py` + `guard.ps1`**：`snapshot` 记录 SHA256 并保存 `node.golden` / `asar.golden`；
   守护轮询哈希，一旦漂移就用 golden 整文件恢复；版本变化时回退到补丁器按当前文件重新定位。

```bash
python tools/patch_guard.py snapshot   # 记录基线
python tools/patch_guard.py ensure     # 检查一次，漂移则恢复
python tools/patch_guard.py status     # 查看状态
```

登录自启用启动文件夹 VBS 拉起 `guard.ps1`（不用 `schtasks`，避免外部命令注册依赖）。

---

## 回滚

```bash
# 补丁级回滚（从 .patch.orig / .asarpatch.orig 恢复）
python tools/patch_node.py --target "<...>/main.node" --rollback
python tools/patch_asar.py --asar "<...>/main.asar" --rollback

# 守护级卸载
python tools/patch_guard.py remove-task
```

或删除 `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\SodaPatchGuard.vbs`。

---

## 已知边界

- 音频码率与可选项由**服务端**下发（`playable.bit_rates`）。本地补丁解锁的是**客户端判定与界面**，服务端未下发的码率不会凭空产生。
- 该应用业务请求走自研网络栈（Cronet 系），自带 HTTPDNS 直连 CDN IP，**不读系统代理，也不认 `--proxy-server`**——所以中间人抓包/改包这条路对它无效。详见报告 §14。
- ASAR 头的 `json_size` 常比真实 JSON 多几个字节（尾部对齐），严格 JSON 解析器会报「无效的 JSON 基元」，需用「解析到第一个完整对象」的语义。

---

## 技术要点索引

详见 `docs/REVERSE_ENGINEERING_REPORT.md`：

| 章节 | 内容 |
| --- | --- |
| §1 | 样本结构与启动链（Electron + Bun `.node` + asar） |
| §2 | 请求签名与风控链（native 加签、MD5 头） |
| §3 | 会员/音质权益判定链 |
| §5 | 补丁点表 |
| §10 | 二进制层：XOR 0xFF 混淆解除、PE 画像、精确偏移 |
| §14 | 架构纠错：为什么中间人层够不着业务流量 |
| §15~§16 | 充值弹窗封堵、单文件 bat 封装踩坑记录 |

---

## 免责
交流q群：870922919
作者不对使用本工具造成的任何后果负责。请确保你对目标软件拥有研究授权，并遵守软件许可协议与当地法律。
