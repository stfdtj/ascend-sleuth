# plog / slog / device / 框架 / dmesg 日志

## 用途

收集 CANN、Device、Host 内核和训练或推理框架的日志，用于对照故障节点与时间窗内的报错。

## 适用环境

- 在运行任务的 Linux 环境读取业务日志。在受影响节点的宿主机读取内核日志。
- 业务用户可读 `~/ascend/log/plog/`；`dmesg`、`/var/log/messages` 和部分 Device 日志需要 root。
- 不同 CANN 版本的日志目录可能不同，先用实际目录核对，不要假设固定路径。

## 权限与影响

- 只读：列目录、读日志、打包。
- 不改日志级别、不重启 slogd、不重启业务进程。
- 打包前按问题时间窗核对日志和轮转文件，保留原始行及前后上下文。

## 采集命令

先确认问题时间窗、时区和受影响 rank。rank 是分布式任务里的进程编号，通常在启动脚本、`rank table` 或训练框架日志里能看到。进入一个新的可写目录。把 `START`、`END`、`PLOG_DIR` 和 `FRAMEWORK_LOG_DIR` 换成现场值；这些变量没有默认值，不能原样照抄。生成的文件保存在当前目录。

```bash
# 问题时间窗；换成故障实际起止时间，并注明时区
START="<故障开始，例如 2026-08-28 10:00>"
END="<故障结束，例如 2026-08-28 10:40>"

# 内核日志；普通用户读不到 dmesg 时跳过，并在回传说明中注明
dmesg -T > dmesg_$(hostname)_$(date +%Y%m%d_%H%M).log

# 系统日志（有 journalctl 时）
journalctl --since "$START" --until "$END" > journal_$(hostname).log

# NPU 状态。先用 npu-smi info -h 核对版本支持的查询，再按需填写受影响的设备 ID。
npu-smi info > npu_smi_info_$(hostname).txt
DEVICE_ID=0
npu-smi info -t board -i "$DEVICE_ID" > "npu_smi_board_$DEVICE_ID.txt"
npu-smi info -t fault -i "$DEVICE_ID" > "npu_smi_fault_$DEVICE_ID.txt"

# plog：必须指向业务用户实际写入的目录。
# 如果当前是 root，$HOME 是 /root，不能直接用它；改成业务用户的路径，例如：
# PLOG_DIR="/home/<业务用户>/ascend/log/plog"
PLOG_DIR="<业务用户的 ascend/log/plog 绝对路径>"
find "$PLOG_DIR" -type f -name '*.log*' -newermt "$START" -print

# 框架 / rank 日志：必须换成现场实际目录，不能保留占位路径。
FRAMEWORK_LOG_DIR="<框架日志目录绝对路径>"
tar -czf "framework_$(hostname).tar.gz" -- "$FRAMEWORK_LOG_DIR"
```

按日志内时间戳检查候选文件和相邻轮转文件。保留覆盖问题窗口的文件，包括事后仍在写入的活动日志。上面的 `find` 按文件修改时间筛选。

在可写的交付目录中运行以下命令。把示例文件名换成上一步选出的相对路径，涵盖受影响的 Host 和 Device 日志。下面的 `host/host-0.log`、`device/device-0.log` 只是格式示例，不能原样照抄。

```bash
tar -czf "plog_$(hostname)_window.tar.gz" -C "$PLOG_DIR" -- "<实际 Host 日志相对路径>" "<实际 Device 日志相对路径>"
```

`npu-smi` 的子命令与参数随版本不同，先用 `npu-smi info -h` 核对；不支持 `-t fault` 时保留 `npu-smi info` 输出即可。`fw`/`framework` 目录找不到时，不要生成 `framework_*.tar.gz`，在回传说明中写清原因。

## 客户需要返回

- `plog_<host>_window.tar.gz`
- `dmesg_<host>_<时间>.log`
- `journal_<host>.log`（有则给）
- `npu_smi_info_<host>.txt`，以及按卡采集的 board/fault 输出（有则给）
- `framework_<host>.tar.gz`（训练或推理框架日志，包括受影响 rank 的输出）
- 问题时间窗与时区、节点名、受影响 rank、任务启动时间

把这些文件发给请求采集的工程师。缺文件时注明失败的命令或无法读取的目录，附上报错。

## 敏感信息

日志可能含 IP、路径、模型名、账号与业务数据。按客户要求脱敏后再流转；不要把无关时间窗的整包日志一起发出。

## 注意

- 日志已被滚动覆盖时如实说明，不要用其他时间窗的日志顶替。
- 多机时先核对各机时钟，再比较「哪个 rank 先报错」。
- Device 日志文件名通常含 `device-<id>`；Host 日志含 `host`，按实际扫描结果确认。
