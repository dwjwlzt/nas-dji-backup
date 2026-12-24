# action5-backup

把插在 NAS 上的大疆相机素材自动备份到 `/vol2`：相机进入 USB 传输模式后，容器自动识别设备、增量复制，按 `设备名/年/月/日/` 归档。不删除、不改名相机上的任何文件。

本项目运行在飞牛 fnOS 的 Docker 上，针对 **USB 大容量存储模式**的大疆设备；Action 5 Pro 和 Osmo 360 已实测能被正确识别。走 MTP 的型号暂不支持。

> 仓库只包含程序和部署文件，不包含 NAS 账号密码、备份数据或运行日志。

## 功能

- 品牌级大疆白名单：USB 厂商信息含 `DJI`，或产品名以 `Osmo`/`DJI` 开头；其他品牌、读卡器、普通 U 盘完全忽略。
- 设备自动发现：相机插上并被 fnOS 自动挂载后自动开始，不需要点 NAS 上的按钮。
- 一个设备一个目录：`OsmoAction5pro/`、`Osmo360/`；同一台设备的机身存储和 microSD 卡合并到同一个日期目录。
- 按拍摄时间归档：`设备名/YYYY/MM/DD/原文件名`。
- 增量备份：目标已有同名且大小相同的文件直接跳过；不重复复制。
- 不覆盖：同名但大小不同自动加 `_1`、`_2` 后缀，两份都保留。
- 原子写入：先写 `.part` 临时文件，校验大小、`fsync` 后再原子改名；中断不会留下看起来完整的半成品。
- 延时摄影沿用旧桌面工具规则：`DCIM/TIMELAPSE/001_XXXX/` 整个文件夹保留在日期目录下，日期按同序号主视频匹配，否则用文件修改时间。
- 备份 `DCIM` 下全部文件，包括 `.MP4`、`.JPG`、`.DNG`、`.LRF`、`.THM`、`.SRT`、`.flac`、`.png` 等，不按扩展名过滤。
- 保留原文件名和修改时间（mtime）。
- 目标文件属主设置为 `PUID:PGID`（默认 `1000:1001`），方便通过飞牛网页和 SMB 访问。
- 容器开机自启（`restart: unless-stopped`）。

## 目录结构

```text
action5-backup/
├── Dockerfile
├── docker-compose.yml
├── src/
│   └── action5_backup/
│       ├── __init__.py
│       ├── __main__.py
│       ├── settings.py     # 全部可修改配置
│       ├── config.py       # 读取并校验 settings.py
│       ├── discovery.py    # USB 设备与挂载发现
│       ├── archive.py      # 扫描、日期、延时摄影规则
│       ├── copying.py      # 原子复制与冲突处理
│       ├── state.py        # 设备目录映射状态
│       └── service.py      # 主循环、调度与日志
└── tests/
    └── test_core.py
```

运行时在 NAS 上的位置：

```text
/vol1/1000/存储空间1/Docker/action5-backup/   程序、compose、data
/vol2/1000/存储空间2/<设备名>/YYYY/MM/DD/      备份文件
```

`data/state.json` 记录 `型号 + 序列号 -> 设备目录名`。同一型号只有一台时目录用型号名；出现第二台同型号时，第一台目录自动重命名为 `型号_SN1`，第二台使用 `型号_SN2`，避免混在一起。

## 工作方式

### 设备识别

1. 在 `/sys/bus/usb/devices` 查找 USB 设备，读取 `manufacturer`、`product`、`idVendor`、`idProduct`、`serial`。
2. 白名单判定：`manufacturer` 含关键字（默认 `dji`），或 `product` 以前缀（默认 `dji`/`osmo`）开头；这两个白名单在 `settings.py` 的 `USB_MANUFACTURER_KEYWORDS`、`USB_PRODUCT_PREFIXES` 中。
3. 从 `/proc/self/mountinfo` 找到该 USB 设备名下的已挂载卷（即 fnOS 自动挂载在 `/vol00/...` 的存储）。
4. 不依赖挂载点名字。实测重插时挂载点会在 `File-Stor_Gadget`、`File-Stor_Gadget_1`、`RemovableDisk` 之间变化，机身和卡的路径还会互换；程序按 USB 父设备和当前挂载状态动态判断。
5. 只有已挂载的卷才参与扫描；插上但走 MTP 的大疆设备没有块设备卷，不会触发备份。

### 日期规则

- 文件名形如 `DJI_YYYYMMDDHHMMSS_NNNN_X.ext` 时，取前 8 位为拍摄日期（如 `DJI_20261224223032_0001_D.MP4` → `2026/12/24`）。
- 文件名不符合该格式（例如 `TIMELAPSE_0001.JPG`、`extra.flac`）时使用文件修改时间。
- 修改时间也不可用的极端情况使用备份当天日期，并在日志中警告。
- 日期按本地时区处理，时区由 `settings.py` 的 `TIMEZONE` 设置（默认 `CST-8`）。

### 目录规则

- `DCIM` 根目录下的文件、以及 `DCIM/DJI_001/`（泛指 `DJI_###`）里的文件：直接放在日期目录下，不保留 `DJI_001` 这一层。
- 其他未知子目录：在日期目录下保留其相对目录结构，避免同名覆盖。
- `DCIM/TIMELAPSE/001_XXXX/`：整个 `001_XXXX` 文件夹保留在日期目录下，例如：

  ```text
  OsmoAction5pro/2026/08/21/001_0002/TIMELAPSE_0001.JPG
  ```

  日期先在所有普通文件里找同序号（`001_0002` 的 `0002`）的视频/照片日期；找到且与照片 mtime 日期有交集时取交集；不一致时用照片 mtime 日期；完全找不到对应视频时也用 mtime 日期；无法判断时用备份当天日期并警告。
- `MISC` 等 `DCIM` 之外的目录不备份。

### 增量、冲突与中断

- 目标存在同名文件且大小相同 → 跳过。
- 目标同名但大小不同 → 依次尝试 `名称_1.扩展名`、`名称_2.扩展名`，不覆盖已有文件。
- 复制先写 `目标文件名.part`，校验字节数、`fsync`、复制时间戳后再原子替换成正式文件名。
- 复制中拔线、相机休眠或 MTP/挂载断开：删除 `.part`，本次失败；下次重插后从整文件重新复制。**不支持断点续传**（16GB 文件中断会重传整个文件）。
- 单个文件失败不会中断其他文件；有失败时日志会汇总失败数量，并在 `RETRY_SECONDS` 后重试。
- 目标磁盘剩余空间低于 `文件大小 + MIN_FREE_BYTES` 时拒绝复制并报错。
- 全程只读源存储：不删卡、不改名、不向相机写入。

### 调度

- 每 `POLL_INTERVAL` 秒检查一次 USB 设备与挂载集合。
- 检测到设备/挂载变化后等待 `SETTLE_SECONDS` 让 fnOS 完成挂载，再开始扫描。
- 默认不做周期重扫（`RESCAN_INTERVAL=0`）：只有 USB 设备出现/消失，或已挂载卷集合变化时才重新扫描；相机一直插着时不会反复遍历存储卡。
- 如需在相机保持连接期间定时补扫新文件，可把 `RESCAN_INTERVAL` 设为大于 0 的秒数（例如 300）。
- 失败重试间隔 `RETRY_SECONDS`（默认 30 秒）。
- 同一个设备重复扫描是幂等的：已备份文件只做 stat，不会重复复制。

### 日志

`INFO` 级别输出给普通用户看，格式是“时间 + 中文状态图标”：

- `📦 自动备份服务已启动`、`📁 备份位置：...`
- `📷 检测到相机：型号（SN ...）`
- `⏳ 正在等待存储卡就绪...`
- `🔍 找到 N 个文件，共大小`
- `📥 需要备份 N 个文件，共大小（已存在 X 个会自动跳过）`
- `⬇️ 正在备份 i/N：文件名（大小）`
- `📁 正在备份延时摄影 001_XXXX → 年/月/日：共 N 个文件，新备份 M 个，共大小`
- `✅ 备份完成：新备份 N 个，跳过 M 个，失败 K 个，共大小，用时 T 秒`
- `✅ 相机里的 N 个文件都已经备份过，本次无需复制`
- `⏏️ 相机已拔出，等待重新插入`
- 错误和警告以 `❌` / `⚠️` 开头，并给出中文原因。

扫描路径、文件 stat 细节、异常堆栈等完整技术日志在 `DEBUG` 级别。需要排查时把 `settings.py` 的 `LOG_LEVEL` 改成 `"DEBUG"`，重新构建并启动即可。

`📷 检测到相机` 在 USB 存储卷出现后立即打印（每 `POLL_INTERVAL` 秒检测一次），不会等 `SETTLE_SECONDS`；随后等待挂载稳定再开始扫描。`⏏️ 相机已拔出` 会延迟 `SETTLE_SECONDS` 确认，避免相机模式切换时反复提示。

## 修改配置（settings.py）

所有可自定义项都集中在 `src/action5_backup/settings.py`，是普通的 Python 常量：

```python
# 容器内路径
TARGET_ROOT = "/vol2/1000/存储空间2"
SOURCE_MOUNT_ROOT = "/vol00"
DATA_DIR = "/app/data"
```

改完保存后必须重新构建镜像并启动：

```bash
cd "/vol1/1000/存储空间1/Docker/action5-backup"
sudo docker compose up -d --build
```

| 配置项 | 默认值 | 说明 |
|---|---|---|
| `TARGET_ROOT` | `/vol2/1000/存储空间2` | 备份根目录（容器内路径），必须已存在 |
| `SOURCE_MOUNT_ROOT` | `/vol00` | USB 存储自动挂载根目录（容器内路径） |
| `DATA_DIR` | `/app/data` | `state.json` 所在目录；改它要同步改 compose 的 `./data:/app/data` 挂载 |
| `PUID` / `PGID` | `1000` / `1001` | 新目录和文件的属主/属组；其他 NAS 用户用 `id -u`、`id -g` 查自己的值 |
| `TIMEZONE` | `CST-8` | 时区，POSIX TZ 格式（中国标准时间 UTC+8） |
| `POLL_INTERVAL` | `3.0` | 检测 USB 设备/挂载变化的间隔（秒） |
| `SETTLE_SECONDS` | `8.0` | 检测到变化后等待挂载稳定的时间（秒） |
| `RESCAN_INTERVAL` | `0.0` | 相机保持连接时的周期重扫间隔（秒）；0 为关闭，只在设备/挂载变化时扫描 |
| `RETRY_SECONDS` | `30.0` | 复制失败后的重试间隔（秒） |
| `MIN_FREE_BYTES` | `536870912` | 目标盘保留空间（字节，默认 512MiB） |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |
| `USB_MANUFACTURER_KEYWORDS` | `("dji",)` | 设备白名单：manufacturer 含这些关键字（不区分大小写） |
| `USB_PRODUCT_PREFIXES` | `("dji", "osmo")` | 设备白名单：product 以这些前缀开头（不区分大小写） |

存储位置的三种常见修改：

1. **只换备份子目录**（仍在 `/vol2` 下）：只改 `TARGET_ROOT`，例如改成 `/vol2/1000/存储空间2/相机备份`。`/vol2` 已经整卷挂进容器，不需要改 compose。
2. **换到另一块盘/卷**：例如目标 `/vol1/1000/存储空间1/相机备份`。除了改 `TARGET_ROOT`，还要在 `docker-compose.yml` 的 `volumes` 里把宿主机卷挂载到容器里相同的路径：

   ```yaml
   volumes:
     - /vol1:/vol1
   ```

   主机路径和容器内路径要一致（这里都写成 `/vol1`）。目标目录不存在时先创建，并确认 docker 有写入权限。
3. **其他 NAS 的 USB 自动挂载根不是 `/vol00`**：改 `SOURCE_MOUNT_ROOT`，同时把 compose 里的 `/vol00:/vol00:rshared` 改成实际根目录，并保持 `rshared` 传播。

注意：`settings.py` 在 Docker 镜像里面，修改后必须加 `--build` 重新构建；只 `restart` 或 `up -d` 不会生效。`TARGET_ROOT` 和 `SOURCE_MOUNT_ROOT` 填的是**容器内路径**，不是宿主机路径；容器只能看到 compose 里挂载进去的目录。

`docker-compose.yml` 只保留 Docker 层面配置：容器名、镜像名、`restart`、`volumes`（宿主机挂载）和日志轮转；改 `TARGET_ROOT`、`SOURCE_MOUNT_ROOT` 或 `DATA_DIR` 时要让 `volumes` 与它一致。

容器默认以 root 运行：需要读取 `/vol00` 的挂载并在目标根目录下创建目录、把新建文件和目录 `chown` 给 `PUID:PGID`。备份文件本身的权限继承相机源文件（`copystat`），目录权限由容器 umask 决定。

## 部署

完整流程（飞牛 fnOS 首次部署；其他系统参考上一节和前置条件）：

### 前置条件

- NAS 上安装 Docker Engine 和 Docker Compose v2。先确认：

  ```bash
  docker --version
  docker compose version
  ```

  执行 docker 命令提示权限不足时，在命令前加 `sudo`。
- 默认配置需要 NAS 上有 `/vol1`（放程序）和 `/vol2/1000/存储空间2`（放备份），并且 `/vol2` 空间足够。
- 相机能通过数据线接入 NAS，并进入「文件传输：USB」模式；fnOS 会把相机自动挂载到 `/vol00/...`。
- 宿主机挂载传播是 shared：`findmnt -T / -o TARGET,PROPAGATION` 显示 `shared`。compose 用 `/vol00:/vol00:rshared`，这样容器运行中插入相机产生的新挂载也能被看到。
- 本项目只在飞牛 fnOS 上实测；其他 NAS 需要确认 `SOURCE_MOUNT_ROOT` 与自动挂载行为。

### 1. 把项目文件放到 NAS

把整个 `action5-backup` 目录（含 `Dockerfile`、`docker-compose.yml`、`src/`）复制到 NAS，例如：

```text
/vol1/1000/存储空间1/Docker/action5-backup/
```

可用飞牛文件管理、SMB 共享或 `scp`。不要漏掉 `src/action5_backup/settings.py`。

### 2. 确认目标目录和存储位置

- 需要的话先按上一节修改 `src/action5_backup/settings.py`，并让 `docker-compose.yml` 的 `volumes` 与新路径匹配。
- 目标根目录必须已经存在（程序不会自动创建根目录）；默认场景它已存在：

  ```bash
  ls -ld "/vol2/1000/存储空间2"
  ```

- 预建状态目录（可选；不存在时 compose 也会创建）：

  ```bash
  cd "/vol1/1000/存储空间1/Docker/action5-backup"
  mkdir -p data
  ```

### 3. 构建 Docker 镜像

```bash
cd "/vol1/1000/存储空间1/Docker/action5-backup"
sudo docker compose build
```

这一步按 `Dockerfile` 构建本地镜像 `action5-backup:local`。第一次需要拉取 `python:3.12-slim-bookworm`，要能访问 Docker 镜像源。确认镜像：

```bash
sudo docker images action5-backup:local
```

也可以跳过单独 build，直接用下一步的 `up -d --build` 一次完成。

### 4. 创建并启动容器

```bash
sudo docker compose up -d
```

等价的一步式（构建 + 启动）：

```bash
sudo docker compose up -d --build
```

检查状态：

```bash
sudo docker compose ps
sudo docker logs -f --tail 50 action5-backup
```

### 5. 验证自动备份

1. 相机开机并连数据线，选择「文件传输：USB」（Action 5 Pro 实测约 3 秒后自动进入）。
2. 日志出现类似：

   ```text
   📷 检测到相机：OsmoAction5pro（SN F65E3AD8）
   🔍 找到 2 个文件，共 21.0 MB
   📥 需要备份 2 个文件，共 21.0 MB
   ⬇️ 正在备份 1/2：DJI_20261224223032_0001_D.LRF（3.1 MB）
   ⬇️ 正在备份 2/2：DJI_20261224223032_0001_D.MP4（17.9 MB）
   ✅ 备份完成：新备份 2 个，跳过 0 个，失败 0 个，共 21.0 MB，用时 1.1 秒
   ```

3. 在 NAS 上确认文件（路径按你的 `settings.py`）：

   ```bash
   ls -l "/vol2/1000/存储空间2/OsmoAction5pro/2026/12/24/"
   ```

4. 再次插拔相机或重启容器，日志应显示 `✅ 相机里的 2 个文件都已经备份过，本次无需复制`（或汇总里的“跳过 2 个、失败 0 个”），不会重复复制。

### 日常维护命令

```bash
cd "/vol1/1000/存储空间1/Docker/action5-backup"

# 查看日志
sudo docker logs -f --tail 50 action5-backup

# 修改了 compose 里的挂载或其他 Docker 参数：重新创建容器
sudo docker compose up -d

# 改了 settings.py 或代码：重新构建并启动
sudo docker compose up -d --build

# 停止并删除容器（镜像、./data 状态文件、备份文件都保留）
sudo docker compose down
```

## 本地开发与测试

项目只使用 Python 标准库（运行时 Python 3.12），没有第三方依赖。

```powershell
# 项目根目录
python -m venv .venv
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Linux 下：

```bash
python3 -m venv .venv
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
```

测试覆盖：日期/序号解析、延时摄影日期匹配、目标路径规则、完整备份流程（含冲突后缀、`TIMELAPSE`、未知子目录、全文件类型、幂等二次运行）、原子写入中断清理、同名冲突查找、设备型号/序列号解析、同型号第二台自动添加 SN 后缀、`mountinfo` 解析、大疆品牌判断。

### 已完成的实际验证（2026-12-24）

- 环境：飞牛 fnOS，Action 5 Pro（SN `F65E3AD8`），2 个测试文件（17.9 MB MP4 + 3.1 MB LRF）。
- 首次备份：写入 `/vol2/1000/存储空间2/OsmoAction5pro/2026/12/24/`，失败数 0。
- 源/目标 SHA-256 完全一致；目标文件 mtime 与源一致；属主 `dwjwlzt:Users`。
- 重启容器后第二次扫描：新备份 0 个、跳过 2 个、失败 0 个。
- 拔下再插上：日志显示相机拔出 → 检测到相机 → 无需复制（跳过 2 个），挂载点变化不影响。
- Osmo 360（SN `E5EEF33E`）已做只读探测：同样走 USB 大容量存储、能被发现，但当时 `DCIM` 为空，未做实际文件复制验证。

## 已知限制与注意事项

- **只支持 USB 大容量存储**。Pocket 3/4 等可能使用 MTP 的大疆型号需要额外实现 MTP 客户端，当前会自动忽略。
- 相机必须开机、连着数据线并进入 USB 传输模式；相机休眠/断线会中断当前文件，下次重插后整文件重传。
- 只做了单台 Action 5 Pro 的完整文件验证；Osmo 360 只验证了设备识别。新固件/新型号如果产品名格式变化，可能需要调整匹配规则。
- **没有通知功能**。飞牛网页/App 通知没有找到面向 Docker 的公开接口；当前反馈方式是 `docker logs` 和 NAS 文件。后续可接飞牛支持的邮件或 Webhook（飞书/钉钉/企业微信）。
- `/vol2` 目前是 RAID0（无冗余），这份备份只有一份；机械盘任一块故障会全部丢失，重要素材请另外保留一份。
- 不做哈希校验（只比较大小并流式复制）；需要更强完整性保障时可在后续版本增加 SHA-256。
- 程序按 USB 大容量存储与挂载状态工作，不依赖相机序列号白名单；任何匹配到的大疆设备（包括无人机等）只要以 USB 大容量存储暴露出已挂载卷，都会被备份。
- 容器重启、NAS 重启由 Docker `restart: unless-stopped` 负责；未在本机实际做 NAS 重启验证。

## 与旧桌面工具的关系

日期正则 `^DJI_(\d{8})\d{6}_(\d{4})_[A-Z]`、`TIMELAPSE/001_XXXX` 的序号匹配逻辑、原子写入、保留 mtime 都来自旧的 Windows 桌面工具「大疆视频归类」（`视频归类v2.1新ui.py`）。差异：

- 旧工具只处理媒体扩展名并跳过 `.THM`/`.SRT`；本程序备份 `DCIM` 下全部文件。
- 旧工具用「大小 + mtime」判断，不一致会覆盖；本程序按之前约定用「同名同大小跳过、不同大小加后缀」，**不覆盖**。
- 旧工具依赖手动运行和硬编码盘符；本程序常驻 NAS，按 USB 设备与动态挂载点工作。

## 版本

- `0.1.0`（2026-12-24）：首个可运行版本，Action 5 Pro 实际备份验证通过；含设备自动发现、品牌白名单、增量备份、冲突后缀、延时摄影归档、原子写入与状态映射。
