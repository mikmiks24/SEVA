#!/usr/bin/env python3
"""Raspberry Pi bring-up self test.

Usage:
  python3 pi_selftest.py            health checks (power, heat, memory, disk, network, SPI and I2C enabled)
  python3 pi_selftest.py spiloop    SPI loopback test: jumper pin 19 (MOSI) to pin 21 (MISO),
                                    and keep the ADXL355 disconnected while you run it
"""
import os
import shutil
import subprocess
import sys

FLAGS = {
    0: "under-voltage now",
    1: "frequency capped now",
    2: "throttled now",
    3: "soft temperature limit now",
    16: "under-voltage has occurred",
    17: "frequency cap has occurred",
    18: "throttling has occurred",
    19: "soft temperature limit has occurred",
}


def sh(cmd):
    try:
        return subprocess.check_output(cmd, shell=True, text=True, stderr=subprocess.STDOUT).strip()
    except Exception as e:
        return "unavailable (%s)" % e


def line(name, ok, detail=""):
    print("%-20s %-6s %s" % (name, "PASS" if ok else "CHECK", detail))


def health():
    try:
        model = open("/proc/device-tree/model").read().strip("\x00\n ")
    except OSError:
        model = "unknown"
    line("Model", "Raspberry Pi" in model, model)
    line("OS", True, sh("grep PRETTY_NAME /etc/os-release | cut -d= -f2 | tr -d '\"'"))

    temp_txt = sh("vcgencmd measure_temp")
    try:
        temp = float(temp_txt.split("=")[1].split("'")[0])
        line("CPU temperature", temp < 70, "%.1f C" % temp)
    except (IndexError, ValueError):
        line("CPU temperature", False, temp_txt)

    thr_txt = sh("vcgencmd get_throttled")
    try:
        thr = int(thr_txt.split("=")[1], 16)
        active = [FLAGS[b] for b in FLAGS if thr & (1 << b)]
        line("Power and throttling", thr == 0, "none" if thr == 0 else ", ".join(active))
    except (IndexError, ValueError):
        line("Power and throttling", False, thr_txt)

    line("Core voltage", True, sh("vcgencmd measure_volts core"))

    mem_kb = 0
    for row in open("/proc/meminfo"):
        if row.startswith("MemTotal"):
            mem_kb = int(row.split()[1])
    line("Memory", mem_kb > 3_500_000, "%.1f GB total" % (mem_kb / 1_048_576))

    free_gb = shutil.disk_usage("/").free / 1e9
    line("Disk free", free_gb > 2, "%.1f GB free" % free_gb)

    net_ok = subprocess.call("ping -c 1 -W 2 8.8.8.8 > /dev/null 2>&1", shell=True) == 0
    line("Network", net_ok, "internet reachable" if net_ok else "no internet (fine if offline)")

    line("SPI enabled", os.path.exists("/dev/spidev0.0"), "/dev/spidev0.0")
    line("I2C enabled", os.path.exists("/dev/i2c-1"), "/dev/i2c-1")
    line("Clock", True, sh("date") + ", NTP synced: " + sh("timedatectl show -p NTPSynchronized --value"))


def spiloop():
    import spidev

    spi = spidev.SpiDev()
    spi.open(0, 0)
    spi.max_speed_hz = 500000
    spi.mode = 0
    tx = [0xA5, 0x5A, 0x3C, 0xC3]
    rx = spi.xfer2(list(tx))
    print("sent", [hex(b) for b in tx], "got", [hex(b) for b in rx])
    print("PASS: the SPI bus works" if rx == tx else "FAIL: check the jumper between pins 19 and 21, and that SPI is enabled")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "spiloop":
        spiloop()
    else:
        health()