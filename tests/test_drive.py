import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import drive


def put(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_finds_every_optical_drive(tmp_path, monkeypatch):
    dev, sys_, proc = tmp_path / "dev", tmp_path / "sys", tmp_path / "proc"
    for name in ("sr0", "sr1", "sr10", "sda", "scd9"):
        put(dev / name)
    put(sys_ / "class/block/sda/device/type", "0\n")
    put(sys_ / "class/block/sr0/device/type", "5\n")
    put(sys_ / "class/block/sr1/device/type", "5\n")
    put(proc / "sys/dev/cdrom/info", "CD-ROM information\n\ndrive name:\t\tsr10\tscd9\tsr1\tsr0\ndrive speed:\t24\t24\t24\t24\n")
    put(sys_ / "bus/scsi/devices/0:0:0:0/type", "0\n")
    put(sys_ / "bus/scsi/devices/1:0:0:0/type", "5\n")
    (sys_ / "bus/scsi/devices/1:0:0:0/block/sr0").mkdir(parents=True)
    put(sys_ / "bus/scsi/devices/2:0:0:0/type", "5\n")
    put(sys_ / "bus/scsi/devices/2:0:0:0/vendor", "ASUS    \n")
    put(sys_ / "bus/scsi/devices/2:0:0:0/model", "DRW-24D5MT\n")
    for k, v in {"PATTERNS": [], "DEV": dev, "SYS": sys_, "PROC": proc}.items():
        monkeypatch.setattr(drive, k, v)
    assert [Path(p).name for p in drive.paths()] == ["scd9", "sr0", "sr1", "sr10"]
    assert drive.missing_driver() == ["ASUS DRW-24D5MT"]


def test_no_access_is_reported(monkeypatch, tmp_path):
    put(tmp_path / "sr0", "x")
    d = drive.Drive(str(tmp_path / "sr0"))
    d.physical = True
    monkeypatch.setattr(d, "_ioctl", lambda *a: (_ for _ in ()).throw(PermissionError()))
    assert d.status() == drive.BLOCKED
