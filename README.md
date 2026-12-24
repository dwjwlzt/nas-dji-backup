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
│       ├── config.py       # 环境变量配置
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
2. 白名单判定：`manufacturer` 含 `DJI`，或 `product` 以 `Osmo`/`DJI` 开头。
3. 从 `/proc/self/mountinfo` 找到该 USB 设备名下的已挂载卷（即 fnOS 自动挂载在 `/vol00/...` 的存储）。
4. 不依赖挂载点名字。实测重插时挂载点会在 `File-Stor_Gadget`、`File-Stor_Gadget_1`、`RemovableDisk` 之间变化，机身和卡的路径还会互换；程序按 USB 父设备和当前挂载状态动态判断。
5. 只有已挂载的卷才参与扫描；插上但走 MTP 的大疆设备没有块设备卷，不会触发备份。

### 日期规则

- 文件名形如 `DJI_YYYYMMDDHHMMSS_NNNN_X.ext` 时，取前 8 位为拍摄日期（如 `DJI_20261224223032_0001_D.MP4` → `2026/12/24`）。
- 文件名不符合该格式（例如 `TIMELAPSE_0001.JPG`、`extra.flac`）时使用文件修改时间。
- 修改时间也不可用的极端情况使用备份当天日期，并在日志中警告。
- 日期按本地时区处理，容器内 `TZ=CST-8`。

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
- 单个文件失败不会中断其他文件；有失败时日志汇总 `failed=N`，并在 `RETRY_SECONDS` 后重试。
- 目标磁盘剩余空间低于 `文件大小 + MIN_FREE_BYTES` 时拒绝复制并报错。
- 全程只读源存储：不删卡、不改名、不向相机写入。

### 调度

- 每 `POLL_INTERVAL` 秒检查一次 USB 设备与挂载集合。
- 检测到设备/挂载变化后等待 `SETTLE_SECONDS` 让 fnOS 完成挂载，再开始扫描。
- 相机保持插着时每 `RESCAN_INTERVAL` 秒再扫描一次（默认 300 秒），用于捕获新增文件，也方便失败重试。
- 失败重试间隔 `RETRY_SECONDS`（默认 30 秒）。
- 同一个设备重复扫描是幂等的：已备份文件只做 stat，不会重复复制。

## 部署

### 前置条件

- NAS 上已有 Docker 和 Docker Compose v2；
- 相机通过数据线接入 NAS，相机进入「文件传输：USB」模式；
- fnOS 能把相机自动挂载到 `/vol00/...`。
- NAS 主机挂载传播必须是 shared（本机实测 `/` 为 `shared`）；compose 用 `/vol00:/vol00:rshared` 把后来插入的新挂载传播进容器。

### 步骤

```bash
# 1. 把本目录同步到 NAS（可用 SMB / scp / 飞牛文件管理）
#    目标：/vol1/1000/存储空间1/Docker/action5-backup/

# 2. 在 NAS 上构建并启动（dwjwlzt 不在 docker 组，需要 sudo）
cd "/vol1/1000/存储空间1/Docker/action5-backup"
sudo docker compose up -d --build

# 3. 查看日志
sudo docker logs -f --tail 50 action5-backup
```

插入 Action 5 Pro 并选择「文件传输：USB」（本机实测约 3 秒后相机会自动进入该模式），日志应出现：

```text
camera detected: OsmoAction5pro (SN F65E3AD8, ...)
found 2 regular files and 0 timelapse folder(s), 2 files total
copied ... -> /vol2/1000/存储空间2/OsmoAction5pro/2026/12/24/...
```

常用操作：

```bash
sudo docker compose -f /vol1/1000/存储空间1/Docker/action5-backup/docker-compose.yml restart
sudo docker compose -f /vol1/1000/存储空间1/Docker/action5-backup/docker-compose.yml logs -f
sudo docker compose -f /vol1/1000/存储空间1/Docker/action5-backup/docker-compose.yml down
```

## 配置

所有配置通过 `docker-compose.yml` 的 `environment` 传入，程序不读取配置文件。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `TZ` | `CST-8` | 容器本地时区（中国标准时间） |
| `TARGET_ROOT` | `/vol2/1000/存储空间2` | 备份根目录，必须已存在 |
| `SOURCE_MOUNT_ROOT` | `/vol00` | fnOS 自动挂载 USB 存储的根目录 |
| `DATA_DIR` | `/app/data` | `state.json` 所在目录 |
| `PUID` / `PGID` | `1000` / `1001` | 新目录和文件的属主/属组 |
| `POLL_INTERVAL` | `3` | 监测间隔（秒） |
| `SETTLE_SECONDS` | `8` | 挂载变化后的稳定等待（秒） |
| `RESCAN_INTERVAL` | `300` | 相机保持连接时的周期重扫间隔（秒），0 为关闭 |
| `RETRY_SECONDS` | `30` | 失败重试间隔（秒） |
| `MIN_FREE_BYTES` | `536870912` | 目标盘保留空间（字节，默认 512MiB） |
| `LOG_LEVEL` | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR` |

容器默认以 root 运行：需要读取 `/vol00` 的挂载并在 `/vol2` 下创建目录、把新建文件和目录 `chown` 给 `PUID:PGID`。备份文件本身的权限继承相机源文件（`copystat`），目录权限由容器 umask 决定。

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

- 环境：飞牛 fnOS，Action 5 Pro（SN `F65E3AD8`），2 个测试文件（17.9MiB MP4 + 3.1MiB LRF）。
- 首次备份：写入 `/vol2/1000/存储空间2/OsmoAction5pro/2026/12/24/`，失败数 0。
- 源/目标 SHA-256 完全一致；目标文件 mtime 与源一致；属主 `dwjwlzt:Users`。
- 重启容器后第二次扫描：`copied=0 skipped=2 failed=0`。
- 拔下再插上：日志出现 `no supported camera connected` → `camera detected` → 再次扫描 `skipped=2`，挂载点变化不影响。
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

## Git 与 GitHub

本目录是一个独立的本地 Git 仓库（分支 `main`），外层 `nas-docker-projects/` 只是用来汇总多个 NAS Docker 项目的总目录，不在 Git 仓库内。当前没有配置远程仓库。

`.gitignore` 已排除 `.venv/`、`__pycache__/`、`data/`、日志和本机缓存；提交中不包含任何凭据或备份数据。后续上传 GitHub 时：

```bash
git remote add origin <your-repository-url>
git push -u origin main
```

暂未添加开源许可证，公开仓库前请自行确定许可证。

## 版本

- `0.1.0`（2026-12-24）：首个可运行版本，Action 5 Pro 实际备份验证通过；含设备自动发现、品牌白名单、增量备份、冲突后缀、延时摄影归档、原子写入与状态映射。
