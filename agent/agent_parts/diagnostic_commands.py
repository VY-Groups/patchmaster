"""Fixed diagnostic argv; never interpret caller-controlled shell syntax."""
LINUX = {
    "hostname": ("hostname",),
    "uname -a": ("uname", "-a"),
    "uptime": ("uptime",),
    "df -h": ("df", "-h"),
    "free -m": ("free", "-m"),
    "whoami": ("whoami",),
    "id": ("id",),
    "lsblk": ("lsblk",),
    "ip addr": ("ip", "addr", "show"),
    "ip route": ("ip", "route", "show"),
}
WINDOWS = {
    "hostname": ("hostname.exe",),
    "whoami": ("whoami.exe",),
    "ipconfig": ("ipconfig.exe",),
    "ipconfig /all": ("ipconfig.exe", "/all"),
}


def diagnostic_argv(command, *, windows):
    if not isinstance(command, str):
        return None
    return (WINDOWS if windows else LINUX).get(command.strip())


def known_diagnostic(command):
    return diagnostic_argv(command, windows=False) is not None or diagnostic_argv(command, windows=True) is not None
