"""Windows toast notifications. Best effort: never raises."""

from __future__ import annotations

import subprocess
import sys

from .winproc import no_window_flags

PS_APP_ID = "{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe"

SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$t = [Security.SecurityElement]::Escape($env:FOX_TOAST_TITLE)
$b = [Security.SecurityElement]::Escape($env:FOX_TOAST_BODY)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:FOX_TOAST_APP).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def toast(title: str, body: str) -> None:
    if sys.platform != "win32":
        return
    import os

    env = dict(os.environ, FOX_TOAST_TITLE=title[:120], FOX_TOAST_BODY=body[:300], FOX_TOAST_APP=PS_APP_ID)
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=no_window_flags(),
        )
    except OSError:
        pass
