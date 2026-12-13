<div align="center">

# 多媒体教室用电监测

通过 TCP 采集投影仪和照明的功率，在教室平面图里查看历史读数、调整上报间隔、暂停或恢复采集。

[运行演示](#运行演示)　·　[协议与实现](#协议与实现)　·　[复现实验](#复现实验)

</div>

![投影仪与照明同时接入后，教室平面图、功率趋势和设备回执的实测界面](evidence/dashboard.png)

## 运行演示

需要 Python 3.10 或更新版本。下载并解压仓库，或克隆仓库后，在包含 `start_demo.py` 的目录运行：

```powershell
python start_demo.py
```

Windows 也可双击 `启动教室监测.cmd`。启动器打开 http://127.0.0.1:8080/ 并启动两个传感器。等到“活跃设备”显示 2 台，选中投影仪，点击“暂停采集”，再切换到教室照明观察它的采样时间。恢复投影仪，设置新的上报间隔后，可在“通信记录”里核对设备回执。在启动器终端按 Ctrl+C 结束演示。历史数据保存在 `classroom.sqlite3`。

默认端口为 TCP 8023（采样）和 8080（网页）。若端口已占用：

```powershell
python start_demo.py --tcp-port 18023 --http-port 18080
```

## 分机部署

在同一课堂局域网中，先在服务器上运行：

```powershell
python server.py --host 0.0.0.0 --tcp-port 8023 --http-port 8080
```

在传感器电脑上运行下面的命令，将 `SERVER_IP` 换成服务器的局域网 IPv4 地址。浏览器访问 `http://SERVER_IP:8080/`。

```powershell
python sensor.py --host SERVER_IP --port 8023 --id 2001 --interval 1
```

## 协议与实现

- `server.py` 按 CRLF（十六进制 `0D 0A`）切分 TCP 字节流中的 JSON 报文，再将功率、设备时间和接收时间写入 SQLite。
- `sensor.py` 建立长连接，使用 `hello` 登记、`data` 上报、`ack` 确认控制请求。服务端通过 `request_id` 匹配下发的命令与设备回执。
- 课程模拟器使用短连接，每次连接上报一条读数。它上报的讲台电脑在最近 10 秒有采样时，页面会标为活跃。
- `web/` 提供教室平面图、设备功率趋势和通信记录，`start_demo.py` 负责启动本机演示。

## 复现实验

```powershell
python verify.py
```

脚本使用临时数据库和空闲端口，验证两台设备并发采集、暂停隔离、间隔调整、恢复、TCP 报文分帧以及服务器重启后的历史留存。

| 记录 | 观测内容 |
| --- | --- |
| [回环测试](evidence/integration.json) | 一台设备暂停后，另一台继续上报；重启后样本仍可查询。 |
| [本机网卡测试](evidence/local-interface.json) | 同一台电脑通过本机网卡地址通信；公开记录隐去了地址。 |
| [原版报文](evidence/teacher-capture.json) | 记录每条连接上的报文、字节数与 CRLF 结尾。 |
| [原版联调](evidence/teacher-acceptance.json) | 教师模拟器上报 6 条，投影仪同时上报 5 条；HTTP 历史与数据库逐条一致。 |
| [网页交互](evidence/browser-ui.json) | 窄屏下的设备切换、回执和超时反馈。 |

持有课程模拟器时，可另行复测。将下面的目录替换为同时包含 `SocketSimulator.exe` 和 `config.json` 的文件夹：

```powershell
python evidence/teacher_acceptance.py "模拟器所在目录" teacher-rerun.json
```
