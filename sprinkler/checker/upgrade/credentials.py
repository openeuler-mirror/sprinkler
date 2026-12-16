"""升级目标凭据 —— 从 blade 行 dict 读取 BMC/OS 密码，转 ConnectionTarget。

blade 行 dict 由调用方提供（bmc_password/os_password 按 Excel 原值存放）；
缺失密码时提示用户输入。
"""

from sprinkler.utils.password_prompt import prompt_password


def blade_to_connection_target(blade_row: dict, kind: str = "cpu_bmc"):
    """将 blade 行转换为 ConnectionTarget（密码缺失时交互式补齐）。

    :param blade_row: blade 行 dict（由调用方提供）
    :param kind: 目标类型，决定使用 BMC 还是 OS 凭据：
        - ``cpu_bmc`` / ``npu_bmc`` / ``sfu_bmc`` / ``roce_bmc`` / ``cpu_1213`` / ``npu_1213`` → BMC 凭据
        - ``cpu_os`` → OS 凭据
    :return: sprinkler.connect.targets.ConnectionTarget
    """
    from sprinkler.connect.targets import ConnectionTarget

    # BMC 目标用 bmc_ip；OS 目标用 os_ip
    if kind.endswith("_os"):
        host = blade_row.get("os_ip", "")
        user = blade_row.get("os_user", "root")
        password = blade_row.get("os_password", "") or prompt_password("os", "OS")
        port = blade_row.get("os_port", 22)
    else:
        host = blade_row.get("bmc_ip", "")
        user = blade_row.get("bmc_user", "Administrator")
        password = blade_row.get("bmc_password", "") or prompt_password("bmc", "BMC")
        port = 22

    return ConnectionTarget(
        name=host,
        host=host,
        port=port,
        user=user,
        password=password,
        meta={
            "kind": kind,
            "blade_id": blade_row.get("id"),
            "device_type": blade_row.get("device_type", ""),
            "cabinet_id": blade_row.get("cabinet_id"),
        },
    )
