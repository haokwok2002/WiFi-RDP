"""按本地自然日追加守护日志，保留当天及之前六天。"""

import re
import stat
import time
from datetime import date, datetime
from pathlib import Path
from typing import Optional


LOG_NAME = re.compile(r"wifi-([0-9]{4}-[0-9]{2}-[0-9]{2})\.log")
RETRY_SECONDS = 30


def _is_link(info):
    return (stat.S_ISLNK(info.st_mode)
            or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _ensure_directory(directory):
    # 逐级检查后再进入子目录，避免 mkdir 或清理时跟随目录链接。
    for path in (*reversed(directory.parents), directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            path.mkdir(exist_ok=True)
            info = path.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise OSError(f"日志目录不可用或为链接：{path}")


def _plain_file(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and not _is_link(info) and info.st_nlink == 1


def _open_log(path):
    try:
        if not _plain_file(path):
            raise OSError(f"日志路径不是普通文件：{path}")
    except FileNotFoundError:
        pass
    return path.open("a", encoding="utf-8", buffering=1)


def _prune(directory, today):
    error = None
    for path in directory.iterdir():
        match = LOG_NAME.fullmatch(path.name)
        if not match:
            continue
        try:
            day = date.fromisoformat(match[1])
        except ValueError:
            continue
        if (today - day).days < 7:
            continue
        try:
            if _plain_file(path):
                path.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            error = exc  # 一个文件暂时无法删除时仍继续检查其余文件。
    if error:
        raise error


class DailyLog:
    def __init__(self, directory: Path):
        self.directory = directory.absolute()
        self._stream = None
        self._day = None
        self._prune_due = True
        self._retry_at = 0
        self._error = None

    @property
    def error(self):
        return self._error

    def close(self):
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
            self._stream = None

    def _failed(self, now, exc):
        self._retry_at = now + RETRY_SECONDS
        if self._error != str(exc):
            self._error = str(exc)
            return self._error
        return None

    def write(self, when: datetime, message: str) -> Optional[str]:
        day = when.date()
        if day != self._day:
            self.close()
            self._day = day
            self._retry_at = 0
        now = time.monotonic()
        try:
            if self._stream is None:
                if now < self._retry_at:
                    return None
                _ensure_directory(self.directory)
                self._stream = _open_log(self.directory / f"wifi-{day}.log")
                self._retry_at = 0
                self._prune_due = True
            self._stream.write(f"{when:%Y-%m-%d %H:%M:%S} {message}\n")
        except (OSError, ValueError) as exc:
            self.close()
            return self._failed(now, exc)

        # 删除旧文件失败时继续写当天的日志，只延后重试清理。
        if self._prune_due and now >= self._retry_at:
            try:
                if self._retry_at:
                    _ensure_directory(self.directory)
                _prune(self.directory, day)
            except OSError as exc:
                return self._failed(now, exc)
            self._prune_due = False
            self._error = None
        return None
