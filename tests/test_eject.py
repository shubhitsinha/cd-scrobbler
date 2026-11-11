import pytest

from cd_scrobbler import disc


class FakeDrive:
    """Simulates a drive whose door stays locked unless explicitly unlocked."""

    def __init__(self, honours_bare_eject=False, ioctl_works=True):
        self.locked = True
        self.open = False
        self.honours_bare_eject = honours_bare_eject
        self.ioctl_works = ioctl_works
        self.calls = []

    def ioctl(self, fd, req, arg=0):
        self.calls.append(req)
        if req == disc._CDROM_LOCKDOOR:
            self.locked = bool(arg)
        elif req == disc._CDROMEJECT and self.ioctl_works and (not self.locked or self.honours_bare_eject):
            self.open = True

    def status(self, device):
        return disc.CDS_TRAY_OPEN if self.open else disc.CDS_DISC_OK


@pytest.fixture
def drive(monkeypatch):
    d = FakeDrive()
    monkeypatch.setattr(disc.os, "open", lambda *a: 99)
    monkeypatch.setattr(disc.os, "close", lambda fd: None)
    monkeypatch.setattr(disc.fcntl, "ioctl", d.ioctl)
    monkeypatch.setattr(disc, "drive_status", d.status)
    monkeypatch.setattr(disc.time, "sleep", lambda s: None)
    return d


def test_unlocks_door_before_eject(drive):
    disc.eject("/dev/sr0")
    assert drive.open
    assert drive.calls[:2] == [disc._CDROM_LOCKDOOR, disc._CDROMEJECT]


def test_falls_back_to_eject_command(drive, monkeypatch):
    drive.ioctl_works = False
    ran = []

    def fake_run(argv, **kw):
        ran.append(argv)
        assert "shell" not in kw
        drive.open = True

    monkeypatch.setattr(disc.shutil, "which", lambda name, path=None: "/usr/bin/eject")
    monkeypatch.setattr(disc.subprocess, "run", fake_run)
    monkeypatch.setattr(disc, "_tray_released", lambda dev, wait_s: drive.open)
    disc.eject("/dev/sr0")
    assert ran == [["/usr/bin/eject", "/dev/sr0"]]


def test_reports_failure(drive, monkeypatch):
    drive.ioctl_works = False
    monkeypatch.setattr(disc.shutil, "which", lambda name, path=None: None)
    monkeypatch.setattr(disc, "_tray_released", lambda dev, wait_s: False)
    with pytest.raises(disc.EjectError):
        disc.eject("/dev/sr0")
