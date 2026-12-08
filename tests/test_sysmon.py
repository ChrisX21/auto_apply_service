from app import sysmon


def make_fake_fs(tmp_path, cpu_line, throttled="0x50000"):
    proc, sys = tmp_path / "proc", tmp_path / "sys"
    (proc / "1").mkdir(parents=True)
    (proc / "42").mkdir()
    (proc / "stat").write_text(f"{cpu_line}\ncpu0 1 2 3 4\n")
    (proc / "meminfo").write_text(
        "MemTotal:         921000 kB\nMemFree: 100000 kB\nMemAvailable:     460500 kB\n"
        "SwapTotal: 1048572 kB\nSwapFree: 948572 kB\n"
    )
    (proc / "loadavg").write_text("0.52 0.40 0.31 1/123 4567\n")
    (proc / "uptime").write_text("93784.12 300000.00\n")
    (proc / "1" / "status").write_text("Name:\tpython\nVmRSS:\t  102400 kB\n")
    (proc / "42" / "status").write_text("Name:\tchrome\nVmRSS:\t   51200 kB\n")
    tz = sys / "class/thermal/thermal_zone0"
    tz.mkdir(parents=True)
    (tz / "temp").write_text("54768\n")
    fw = sys / "devices/platform/soc/soc:firmware"
    fw.mkdir(parents=True)
    (fw / "get_throttled").write_text(throttled + "\n")
    return proc, sys


def test_readings(tmp_path, monkeypatch):
    proc, sys = make_fake_fs(tmp_path, "cpu  100 0 100 700 100 0 0 0 0 0")
    monkeypatch.setattr(sysmon, "PROC", proc)
    monkeypatch.setattr(sysmon, "SYS", sys)
    monkeypatch.setattr(sysmon, "_prev_cpu", None)
    sysmon.history.clear()

    first = sysmon.take_sample()
    assert first.cpu_pct is None  # needs two readings
    assert first.temp_c == 54.8
    assert first.mem_used_pct == 50.0
    assert first.app_mem_mb == 150.0
    assert first.load1 == 0.52

    # +300 busy, +100 idle jiffies -> 75 %
    (proc / "stat").write_text("cpu  250 0 250 800 100 0 0 0 0 0\n")
    assert sysmon.take_sample().cpu_pct == 75.0

    assert sysmon.throttled() == ["under-voltage has occurred", "throttling has occurred"]
    assert sysmon.uptime_s() == 93784.12
    assert sysmon.human_duration(93784) == "1d 2h"
    assert len(sysmon.series("temp_c")) == 2


def test_missing_files_are_tolerated(tmp_path, monkeypatch):
    monkeypatch.setattr(sysmon, "PROC", tmp_path / "nope")
    monkeypatch.setattr(sysmon, "SYS", tmp_path / "nope")
    s = sysmon.take_sample()
    assert s.cpu_pct is None and s.temp_c is None and s.app_mem_mb is None
    assert sysmon.throttled() is None


def test_sparkline():
    assert sysmon.sparkline([(0, 5)], 0, 10) == ""
    assert sysmon.sparkline([(0, 0), (10, 10)], 0, 10, width=100, height=50) == "0.0,50.0 100.0,0.0"
