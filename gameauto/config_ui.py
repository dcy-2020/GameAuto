# 配置描述（供 GUI 显示提示和分组）
CONFIG_HELP = {
    "okww_path": ("鸣潮 - 脚本目录", "ok-ww 的安装目录路径"),
    "okww_exe": ("鸣潮 - 可执行文件", "ok-ww.exe 的完整路径"),
    "okww_log_dir": ("鸣潮 - 日志目录", "ok-ww 日志输出目录"),
    "maaend_path": ("终末地 - 脚本目录", "MaaEnd 的安装目录路径"),
    "maaend_exe": ("终末地 - 可执行文件", "MaaEnd.exe 的完整路径"),
    "maaend_log_dir": ("终末地 - 日志目录", "MaaEnd 日志输出目录"),
    "ww_game_exe": ("鸣潮 - 游戏本体", "Wuthering Waves.exe 的完整路径"),
    "ef_game_exe": ("终末地 - 游戏本体", "Endfield.exe 的完整路径"),
    "oknte_path": ("异环 - 脚本目录", "ok-nte 的安装目录路径"),
    "oknte_exe": ("异环 - 可执行文件", "ok-nte.exe 的完整路径"),
    "oknte_log_dir": ("异环 - 日志目录", "ok-nte 日志输出目录"),
    "nte_max_retries": ("异环 - 最大重试", "异环任务失败后最多尝试次数（包含首次）"),
    "nte_cache_completed_today": ("异环 - 跳过今日已完成", "按本地日期记录完整完成的日常；当天再次运行跳过，下一天正常执行"),
    "nte_furniture_not_fully_unlocked": ("异环 - 异象家具未完全解锁", "仅在已确认未完全解锁时开启：奖励未能全部领取仅提示，不判失败；完整解锁后关闭"),
    "nte_account_profile": ("异环 - 账号标识", "同一标识对应同一游戏账号；手动切换账号时修改此标识，或关闭今日已完成判断"),
    "enable_oknte": ("异环 - 启用", "是否执行异环日常任务"),
    "enable_okww": ("鸣潮 - 启用", "是否执行鸣潮日常任务"),
    "enable_maaend": ("终末地 - 启用", "是否执行终末地日常任务"),
    "okww_total_accounts": ("鸣潮 - 账号总数", "预期处理的账号数量"),
    "okww_expected_accounts": ("鸣潮 - 账号列表", "账号尾号列表，如 [\"1234\", \"5678\"]"),
    "okww_run_mode": ("鸣潮 - 运行模式", "1=单账号, 2=多账号"),
    "ww_max_retries": ("鸣潮 - 最大重试", "单个任务最多尝试次数（包含首次）"),
    "ww_update_timeout": ("鸣潮 - 启动器更新最长等待(秒)", "检测到本次启动正在更新时最多等待 1800 秒（30 分钟）；引擎启动后恢复日志超时，仍受单次任务总时限约束"),
    "ww_login_focus_recovery": ("鸣潮 - 登录等待时恢复前台", "重复等待登录 30 秒后最多检查两次，间隔至少 60 秒；只恢复属于游戏的后台窗口，不点击登录、不改变成功判定"),
    "ef_delivery_failure_notice": ("终末地 - 转交委托失败仅提示", "仅对明确失败的转交委托生效，其他任务失败、超时与异常退出仍正常处理"),
    "ef_max_retries": ("终末地 - 最大重试", "单个任务最多尝试次数（包含首次）"),
    "watchdog_interval": ("看门狗 - 检查间隔(秒)", "看门狗轮询日志间隔"),
    "log_timeout": ("超时 - 日志超时(秒)", "鸣潮、异环日志无活动时的超时判断；终末地使用独立设置"),
    "maaend_log_timeout": ("终末地 - 日志无活动超时(秒)", "默认 1800 秒（30 分钟），为协议空间等长任务留出时间；仍受单次任务和程序总时限约束"),
    "retry_wait": ("重试 - 等待时间(秒)", "重试之间的等待时间"),
    "global_task_timeout": ("超时 - 单个任务超时(秒)", "单个任务最大允许运行时间"),
    "max_program_runtime": ("超时 - 程序总运行时间(秒)", "程序从启动到强制结束的最大总时间，默认10800秒(3小时)"),
    "boot_max_wait": ("开机 - 最大等待(秒)", "等待系统就绪的最长时间"),
    "cleanup_wait_first": ("清理 - 首轮等待(秒)", "进程清理后首轮等待时间"),
    "cleanup_wait_check": ("清理 - 复查等待(秒)", "进程清理复查等待时间"),
    "window_activate_wait": ("窗口 - 激活缓冲(秒)", "窗口激活后的缓冲时间"),
    "process_start_wait": ("进程 - 启动等待(秒)", "进程启动后的缓冲时间"),
    "auto_shutdown": ("关机 - 自动关机", "任务完成后是否自动关机"),
    "auto_exit_on_finish": ("退出 - 自动退出程序", "任务完成或总超时后自动退出；手动停止不退出"),
    "shutdown_timeout_seconds": ("关机 - 确认超时(秒)", "关机确认弹窗超时秒数"),
    "schedule_enabled": ("计划任务 - 启用", "是否创建 Windows 每日定时任务"),
    "schedule_time": ("计划任务 - 执行时间", "每日自动运行的时间，格式 HH:MM"),
    "schedule_task_name": ("计划任务 - 任务名", "Windows 任务计划程序中的任务名称"),
    "report_log_path": ("日志 - 报告保存路径", "运行报告日志保存目录"),
    "wifi_primary": ("网络 - 主WiFi", "首选WiFi SSID"),
    "wifi_backup": ("网络 - 备用WiFi", "备用WiFi SSID"),
    "dingtalk_webhook": ("钉钉 - Webhook URL", "钉钉机器人 Webhook 地址"),
    "dingtalk_secret": ("钉钉 - Secret", "钉钉机器人加签密钥"),
    "dingtalk_at_mobiles": ("钉钉 - @手机号", "紧急告警时 @ 的手机号列表"),
    "send_detailed_dingtalk": ("钉钉 - 详细报告", "是否发送结构化执行报告"),
    "dingtalk_max_message_length": ("钉钉 - 消息长度上限", "钉钉消息最大字符数"),
    "round_interval": ("轮次 - 间隔(秒)", "多轮执行时的间隔时间"),
    "total_rounds": ("轮次 - 总轮数", "总共执行的轮数"),
    "enable_ai_assist": ("AI - 启用", "巡检时向所选服务商 发送前台游戏窗口截图，允许受限弹窗恢复"),
    "ai_provider": ("AI - 服务", "aliyun 用 DASHSCOPE_API_KEY，deepseek 用 DEEPSEEK_API_KEY，custom 用 GAMEAUTO_AI_API_KEY"),
    "ai_base_url": ("AI - API 地址", "预设地址固定。custom 需与环境变量 GAMEAUTO_AI_BASE_URL 一致，不含 /chat/completions"),
    "ai_input_price": ("AI - 输入单价", "元/百万 tokens，输入或输出单价为 0 时不估价"),
    "ai_cached_price": ("AI - 缓存命中单价", "元/百万 tokens，设为 0 时按普通输入价估算"),
    "ai_output_price": ("AI - 输出单价", "元/百万 tokens，按所选模型填写"),
    "ai_model": ("AI - 模型", "图像识别与结构化动作判断"),
    "ai_patrol_effort": ("AI - 只读巡检强度", "定期观察、协议空间等只读检查默认用 low"),
    "ai_reasoning_effort": ("AI - 异常恢复强度", "异常检查、弹窗恢复和鸣潮菜单辅助默认用 medium"),
    "ai_escalation_effort": ("AI - 多次未恢复强度", "同阶段两次操作后仍未推进时默认用 high，最低沿用异常恢复强度"),
    "ai_trigger_timeout": ("AI - 触发超时(秒)", "日志静默多久触发AI检查"),
    "ai_repeat_timeout": ("AI - 重复日志(秒)", "连续多个周期出现相同内容时复查，0 关闭"),
    "ai_scene_interval": ("AI - 画面采样(秒)", "本机每 20 秒采样，检查时可发送近期缩略图"),
    "ai_scene_timeout": ("AI - 画面停滞(秒)", "至少三次相似采样且持续达到设定时长，0 关闭采样"),
    "ai_progress_timeout": ("AI - 阶段未推进(秒)", "阶段长期没有变化时观察，0 关闭"),
    "ai_patrol_interval": ("AI - 定期巡检(秒)", "距上次检查达到间隔后巡检，协议空间只观察，0 关闭定期巡检"),
    "ai_max_attempts": ("AI - 最大尝试", "每次任务尝试的检查上限，含巡检，设为 0 关闭采样和 AI"),
    "ai_api_timeout": ("AI - API超时(秒)", "单次等待上限，默认 90 秒"),
    "ai_click_confidence": ("AI - 点击置信度", "低于此置信度的 AI 点击或按键将被拒绝"),
}

# 配置分组（对应 GUI Tab）
CONFIG_GROUPS = {
    "general": {
        "label": "总设置",
        "keys": [
            "report_log_path", "auto_shutdown", "auto_exit_on_finish", "shutdown_timeout_seconds",
            "schedule_enabled", "schedule_time", "schedule_task_name",
            "total_rounds", "round_interval", "watchdog_interval",
            "log_timeout", "global_task_timeout", "max_program_runtime",
            "retry_wait", "boot_max_wait", "cleanup_wait_first",
            "cleanup_wait_check", "window_activate_wait", "process_start_wait",
        ],
    },
    "okww": {
        "label": "鸣潮",
        "keys": [
            "enable_okww", "okww_path", "okww_exe", "okww_log_dir",
            "ww_game_exe", "okww_run_mode", "okww_total_accounts",
            "okww_expected_accounts", "ww_max_retries", "ww_update_timeout", "ww_login_focus_recovery",
        ],
    },
    "maaend": {
        "label": "终末地",
        "keys": [
            "enable_maaend", "maaend_path", "maaend_exe", "maaend_log_dir",
            "ef_game_exe", "ef_max_retries", "ef_delivery_failure_notice", "maaend_log_timeout",
        ],
    },
    "oknte": {
        "label": "异环",
        "keys": [
            "enable_oknte", "oknte_path", "oknte_exe", "oknte_log_dir",
            "nte_max_retries", "nte_cache_completed_today", "nte_furniture_not_fully_unlocked", "nte_account_profile",
        ],
    },
    "dingtalk": {
        "label": "钉钉",
        "keys": [
            "dingtalk_webhook", "dingtalk_secret", "send_detailed_dingtalk",
            "dingtalk_at_mobiles", "dingtalk_max_message_length",
        ],
    },
    "ai": {
        "label": "AI",
        "keys": [
            "enable_ai_assist", "ai_provider", "ai_base_url",
            "ai_model", "ai_input_price", "ai_cached_price", "ai_output_price",
            "ai_patrol_effort", "ai_reasoning_effort", "ai_escalation_effort",
            "ai_trigger_timeout", "ai_repeat_timeout", "ai_scene_interval", "ai_scene_timeout",
            "ai_progress_timeout", "ai_patrol_interval", "ai_max_attempts", "ai_api_timeout", "ai_click_confidence",
        ],
    },
    "network": {
        "label": "网络",
        "keys": [
            "wifi_primary", "wifi_backup",
        ],
    },
}



CONFIG_HELP.update({
    "shutdown_on_failure": ("关机 - 失败后也关机", "仅在自动关机已启用时生效；停止和总超时始终不关机"),
    "maaend_instance": ("终末地 - 任务实例", "MaaEnd 中的任务实例名称，默认全套日常"),
    "nte_game_exe": ("异环 - 游戏本体", "用于准确识别游戏窗口和清理进程"),
    "switcher_template_dir": ("鸣潮 - 切号截图目录", "多账号截图必须对应当前分辨率；包含 acc_尾号.png 等模板"),
    "ww_account_strategy": ("鸣潮 - 切号方式", "external=本程序逐号调度；engine=交由 ok-ww 内部多账号流程"),
    "network_check_enabled": ("网络 - 启用检查", "关闭后跳过网络探测和 WiFi 恢复"),
    "network_probe_hosts": ("网络 - 探测主机", "依次连接其中任意一个主机成功即通过，不代表游戏服务器可用"),
    "network_probe_port": ("网络 - 探测端口", "默认 443"),
    "network_probe_timeout": ("网络 - 单次超时", "单个主机连接超时秒数"),
    "log_retention_days": ("日志 - 保留天数", "仅清理本程序创建的过期归档目录"),
    "log_history_limit": ("日志 - 内存行数", "GUI 和内存日志的容量上限"),
    "history_retention_runs": ("历史 - 保留次数", "保留最近多少次完整执行报告"),
    "ai_action_cooldown": ("AI - 冷却时间", "两次 AI 请求之间最少等待秒数"),
    "ai_max_image_width": ("AI - 截图最大宽度", "缩放窗口截图以减少上传体积，点击坐标自动映射"),
})
CONFIG_GROUPS["general"]["keys"] += ["shutdown_on_failure", "log_retention_days", "log_history_limit", "history_retention_runs"]
CONFIG_GROUPS["okww"]["keys"] += ["ww_account_strategy", "switcher_template_dir"]
CONFIG_GROUPS["maaend"]["keys"] += ["maaend_instance"]
CONFIG_GROUPS["oknte"]["keys"] += ["nte_game_exe"]
CONFIG_GROUPS["network"]["keys"] += ["network_check_enabled", "network_probe_hosts", "network_probe_port", "network_probe_timeout"]
CONFIG_GROUPS["ai"]["keys"] += ["ai_action_cooldown", "ai_max_image_width"]
