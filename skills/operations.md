# 主机、服务、通信和传感器运维
1. 用 get_service_status 和 get_error_logs 确认来源、服务状态、错误计数和最早记录。需要逐条事件时查 get_system_logs。
2. 资源不足时用 get_cpu_info、get_memory_info、get_cpu_temperature 查看运行助手的主机。
3. 结合问题选择串口、电机、IMU、CAN、ROS 2 节点、日志或话题频率。未配置、未采集和已报告故障分别列出。
4. 按时间核对日志与同期观测，先列异常证据，再给排查建议。只读诊断，不执行控制或重启。
