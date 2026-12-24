"""用户可修改的存储位置配置。

这里写的是容器内看到的路径。修改后需要重新构建镜像并启动容器：

    sudo docker compose up -d --build

TARGET_ROOT:
    备份写入的根目录，默认 /vol2/1000/存储空间2。
    只是想在当前卷里换子目录（例如 /vol2/1000/存储空间2/相机备份），改这里即可。
    如果要换到另一个卷（例如 /vol1/...），除了改这里，还要在 docker-compose.yml
    的 volumes 里把宿主机的那个卷挂载到容器里相同的路径。

SOURCE_MOUNT_ROOT:
    NAS 自动挂载 USB 存储的根目录，默认 /vol00（飞牛 fnOS）。
    如果 NAS 的 USB 自动挂载根目录不同，修改这里，并同步修改
    docker-compose.yml 的 volumes 挂载（保持 rshared 传播）。
"""

# 备份根目录（容器内路径）
TARGET_ROOT = "/vol2/1000/存储空间2"

# USB 存储自动挂载根目录（容器内路径）
SOURCE_MOUNT_ROOT = "/vol00"
