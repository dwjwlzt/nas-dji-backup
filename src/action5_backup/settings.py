"""用户可以修改的全部配置。

这里写的是容器内路径和运行参数。修改后需要重新构建镜像并启动容器：

    sudo docker compose up -d --build

注意：
- TARGET_ROOT / SOURCE_MOUNT_ROOT / DATA_DIR 是容器内路径，宿主机路径由
  docker-compose.yml 的 volumes 挂载决定，改目录时要让两处一致。
- 如果只是换目标卷里的子目录（例如 /vol2/1000/存储空间2/相机备份），改
  TARGET_ROOT 即可；换到另一个卷（例如 /vol1/...）还要在 compose 里加挂载。
- SOURCE_MOUNT_ROOT 默认 /vol00（飞牛 fnOS 自动挂载 USB 存储的根目录）；
  其他 NAS 要改成实际自动挂载根，并同步修改 compose 的 rshared 挂载。
"""

# 以下三个是容器内路径
TARGET_ROOT = "/vol2/1000/存储空间2"
SOURCE_MOUNT_ROOT = "/vol00"
DATA_DIR = "/app/data"

# 新目录/文件的属主和属组
PUID = 1000
PGID = 1001

# 时区（POSIX TZ 格式，默认中国标准时间 UTC+8）
TIMEZONE = "CST-8"

# 运行节奏（秒）
POLL_INTERVAL = 3.0        # 检测 USB 设备/挂载变化的间隔
SETTLE_SECONDS = 8.0       # 检测到变化后等待挂载稳定的时间
RESCAN_INTERVAL = 0.0      # 相机保持连接时的周期重扫间隔；0=关闭，只在设备/挂载变化时扫描
RETRY_SECONDS = 30.0       # 复制失败后的重试间隔

# 目标盘至少保留的空闲空间（字节，默认 512 MiB）
MIN_FREE_BYTES = 512 * 1024 * 1024

# 日志级别：DEBUG / INFO / WARNING / ERROR
LOG_LEVEL = "INFO"

# 设备白名单（不区分大小写）
# manufacturer 含任一关键字，或 product 以任一前缀开头，就认为是目标设备。
USB_MANUFACTURER_KEYWORDS = ("dji",)
USB_PRODUCT_PREFIXES = ("dji", "osmo")
