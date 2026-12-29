"""Match a visible player's transport bar via documented Windows UI Automation.
Only named controls in the matching playback bar are eligible. No global input.
"""
from contextlib import suppress
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import math
import re
from urllib.parse import urlsplit

import comtypes
import psutil

try:
    from comtypes.gen import UIAutomationClient as UIA
except ImportError:
    from comtypes.client import GetModule
    UIA = GetModule('UIAutomationCore.dll')


def norm(value):
    return " ".join((value or "").casefold().replace("ё", "е").split()).strip()


def clean_label(value):
    return re.sub(r'[«»"“”’‘]', '', norm(value)).strip()


VOLUME = {"громкость", "управление громкостью", "изменение громкости", "регулировка громкости", "уровень громкости",
          "изменить громкость", "ползунок громкости", "громкость плеера", "volume",
          "volume slider", "change volume", "volume control", "adjust volume", "volume level"}
MUTE = {"отключить звук", "выключить звук", "приглушить", "mute", "mute sound"}
UNMUTE = {"включить звук", "вернуть звук", "unmute", "unmute sound"}
NEXT = {"далее", "вперед", "включить следующий трек", "следующий трек в очереди", "play next track", "следующий", "следующий трек", "следующая композиция",
        "следующая песня", "к следующему треку", "next", "next track", "skip to next"}
PREV = {"назад", "включить предыдущий трек", "предыдущий трек в очереди", "play previous track", "предыдущий", "предыдущий трек", "предыдущая композиция",
        "предыдущая песня", "к предыдущему треку", "previous", "previous track", "skip to previous"}
SAVE_SP = {"добавить в плейлист любимые треки", "добавить в любимые треки",
           "сохранить в любимые треки", "добавить в медиатеку", "сохранить в медиатеке",
           "save to your library", "save to liked songs", "add to liked songs",
           "add to your library", "like song"}
SAVED_SP = {"удалить из любимых треков", "удалить из плейлиста любимые треки",
            "убрать из любимых треков", "remove from liked songs", "remove from your library",
            "удалить из медиатеки", "убрать из медиатеки", "unlike song"}
YANDEX = "Яндекс Музыка"
STORE_APP = "a025c540.yandex.music_vfvw9svesycw6!app"
SAVE_YA = {"добавить трек в мою музыку", "добавить в мою музыку", "add track to my music",
           "добавить в любимые треки", "добавить трек в избранное", "лайкнуть трек",
           "добавить трек в мне нравится", "добавить трек в плейлист мне нравится",
           "добавить в список мне нравится", "добавить в любимое", "лайк", "like song",
           "добавить трек в понравившиеся", "поставить отметку мне нравится", "добавить в понравившиеся",
           "мне нравится этот трек", "мне нравится трек", "нравится трек", "мне нравится", "нравится", "поставить лайк", "поставить лайк треку",
           "добавить в коллекцию", "добавить трек в коллекцию", "добавить в избранное",
           "добавить в мне нравится", "добавить в плейлист мне нравится",
           "like", "like track", "like this track", "add to collection", "add to favorites"}
SAVED_YA = {"убрать из моей музыки", "удалить трек из моей музыки", "удалить из фонотеки",
            "удалить из моей музыки", "remove track from my music", "убрать лайк с трека",
            "отменить лайк", "отменить отметку мне нравится", "трек уже в коллекции",
            "убрать трек из коллекции", "трек вам нравится", "вам нравится этот трек", "убрать из плейлиста мне нравится",
            "убрать трек из плейлиста мне нравится", "удалить из плейлиста мне нравится",
            "трек в коллекции", "вы поставили лайк", "убрать из любимых треков",
            "remove from liked songs", "remove from my music", "убрать лайк", "снять лайк", "снять лайк с трека", "убрать из коллекции",
            "удалить из коллекции", "удалить трек из коллекции", "убрать из избранного",
            "больше не нравится", "убрать из мне нравится", "unlike", "unlike track",
            "remove like", "remove from collection", "remove from favorites"}
CHOOSER = {"добавить в плейлист", "add to playlist", "add to a playlist"}
BROWSERS = {"chrome.exe", "msedge.exe", "browser.exe", "firefox.exe", "brave.exe", "opera.exe"}
YA_MUSIC = {"яндекс музыка.exe", "яндекс.музыка.exe", "yandex music.exe",
            "yandexmusic.exe", "yandex.music.exe", "yandex-music.exe", "y.music.exe"}
MUSIC = {"spotify.exe", "vlc.exe", "aimp.exe", "musicbee.exe", "foobar2000.exe",
         "applemusic.exe", "tidal.exe", "deezer.exe", "music.ui.exe", "wmplayer.exe"} | YA_MUSIC


def players_for(app_id):
    """Match the SMTC owner, never the loudest session or a partial process name."""
    app = norm(app_id).replace("/", "\\").rsplit("\\", 1)[-1]
    if app in ("spotify", "spotify.exe") or app.startswith("spotifyab.spotifymusic_"):
        return {"spotify.exe"}
    if app in {STORE_APP, STORE_APP.split("!")[0], "a025c540.yandex.music", "y.music", "y.music.exe"}:
        return {"y.music.exe"}
    if app in YA_MUSIC or app + ".exe" in YA_MUSIC or app.startswith(("yandex.music_", "yandexmusic_")) or app in {
            "ru.yandex.music", "ru.yandex.desktop-music", "ru.yandex.yandexmusic",
            "ru.yandex.music.desktop", "ru.yandex.desktop.music", "ru.yandex.desktopmusic",
            "com.yandex.music", "yandexmusicdesktop", "yandex.music.desktop", "ru.yandex.yandex-music",
            "com.squirrel.yandexmusic.yandexmusic", "com.squirrel.yandexmusic.yandex music",
            "com.squirrel.yandex-music.yandex music", "ru.yandex.desktop-music.exe"}:
        return YA_MUSIC - {"y.music.exe"}
    if app.startswith("microsoft.zunemusic_"):
        return {"music.ui.exe"}
    if app.startswith("appleinc.applemusic_"):
        return {"applemusic.exe"}
    if app in {"yandex", "yandexbrowser", "yandex.browser"}:
        return {"browser.exe"}
    for exe in MUSIC | BROWSERS:
        if app in (exe, exe[:-4]):
            return {exe}
    return set()


def is_yandex(app_id):
    return not players_for(app_id).isdisjoint(YA_MUSIC)


def windows(names):
    user = ctypes.WinDLL("user32")
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    found = []
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumChildWindows.argtypes = [wintypes.HWND, callback, wintypes.LPARAM]

    # UWP has a generic top-level frame. Only accept its actual Y.Music
    # child, never the frame host itself or any other Store application.
    @callback
    def child(hwnd, _):
        pid = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        with suppress(psutil.Error, OSError):
            if norm(psutil.Process(pid.value).name()) == "y.music.exe":
                found.append((hwnd, "y.music.exe"))
                return False
        return True

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        if user.IsWindowVisible(hwnd):
            pid = wintypes.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            with suppress(psutil.Error, OSError):
                name = norm(psutil.Process(pid.value).name())
                if name in names:
                    found.append((hwnd, name))
                elif name == "applicationframehost.exe" and "y.music.exe" in names:
                    user.EnumChildWindows(hwnd, child, 0)
        return True

    user.EnumWindows(visit, 0)
    return list(dict.fromkeys(found))


def pattern(element, kind):
    if not element:
        return None
    with suppress(Exception):
        obj = element.GetCurrentPattern(getattr(UIA, "UIA_" + kind + "PatternId"))
        if obj:
            return obj.QueryInterface(getattr(UIA, "IUIAutomation" + kind + "Pattern"))
    return None


def like_kind(service, name, checked=None):
    text = clean_label(name)
    if service == "Spotify":
        add, saved = SAVE_SP, SAVED_SP
        if text in CHOOSER:
            return "chooser"
    elif service == "Яндекс Музыка":
        add, saved = SAVE_YA, SAVED_YA
    else:
        return ""
    if text in saved:
        return "saved"
    if text in add:
        return "saved" if checked is True else "add"
    return ""


def volume_name(label):
    return re.sub(r'[, :]*\d+([.,]\d+)?\s*%$', '', norm(label)) in VOLUME


def is_track(names, title, artist):
    title, artist = norm(title), norm(artist)
    if not title:
        return False
    if artist and any(f"{a} {dash} {b}" in names for dash in ("—", "–", "-")
                      for a, b in ((title, artist), (artist, title))):
        return True
    if title not in names:
        return False
    if not artist or artist in names:
        return True
    parts = [s.strip() for s in re.split(r', | & | feat\. | ft\. |; ', artist) if s.strip()]
    return bool(parts) and all(part in names for part in parts)


def invoke_button(element):
    if not element or not element.CurrentIsEnabled:
        return False
    action = pattern(element, "Invoke")
    if action:
        action.Invoke()
        return True
    action = pattern(element, "Toggle")
    if action:
        action.Toggle()
        return True
    return False


def prop(element, name):
    with suppress(Exception):
        value = getattr(element, "Current" + name)
        if isinstance(value, str):
            return norm(value)
    return ""


def action_label(value):
    # Clients append shortcut hints such as "(L)" or " · Ctrl+L".
    label = clean_label(value).strip(" .…")
    return re.sub(r"\s+(?:[·,]\s*)?\(?(?:(?:ctrl|alt|shift)\+)*[a-zа-я]\)?$", "", label)


LIKE_IDS = {"likebutton", "compactdesktoplikebutton", "liketrackbutton", "tracklikebutton"}
NEUTRAL_YA = {"нравится", "мне нравится", "like", "лайк", "like track", "like song"}


def heart_labels(button):
    return {action_label(prop(button, name))
            for name in ("Name", "HelpText", "FullDescription", "ItemStatus")} - {""}


def is_heart(service, button):
    if service != YANDEX:
        return bool(like_kind(service, button.CurrentName))
    if prop(button, "AutomationId") in {"dislikebutton", "disliketrackbutton"}:
        return False
    labels = heart_labels(button)
    if labels & {"не нравится", "поставить дизлайк", "дизлайк", "dislike", "dislike track"}:
        return False
    return bool(labels & (SAVE_YA | SAVED_YA) or prop(button, "AutomationId") in LIKE_IDS)


def checked_state(button):
    toggle = pattern(button, "Toggle")
    if toggle:
        value = toggle.CurrentToggleState
        # Treat indeterminate as ineligible for a click.
        return bool(value) if value in (0, 1) else "mixed"
    with suppress(Exception):
        props = norm(button.GetCurrentPropertyValue(UIA.UIA_AriaPropertiesPropertyId))
        match = re.search(r"(?:^|;)\s*(?:checked|pressed|selected)\s*=\s*(true|false|mixed)\b", props)
        if match:
            return "mixed" if match[1] == "mixed" else match[1] == "true"
    selected = pattern(button, "SelectionItem")
    if selected:
        return bool(selected.CurrentIsSelected)
    with suppress(Exception):
        # MSAA STATE_SYSTEM_PRESSED / STATE_SYSTEM_CHECKED. A missing flag
        # alone does not establish that a generic button is unchecked.
        if pattern(button, "LegacyIAccessible").CurrentState & 0x18:
            return True
    return None


def like_state(service, button):
    if not button or not button.CurrentIsEnabled or not is_heart(service, button):
        return ""
    checked = checked_state(button)
    if checked == "mixed":
        return ""
    if service != YANDEX:
        return like_kind(service, button.CurrentName, checked)
    labels = heart_labels(button)
    if checked is True or labels & SAVED_YA:
        return "saved"
    if checked is False or labels & (SAVE_YA - NEUTRAL_YA):
        return "add"
    return ""


def slider_bounds(slider):
    low, high, value = float(slider.CurrentMinimum), float(slider.CurrentMaximum), float(slider.CurrentValue)
    if (slider.CurrentIsReadOnly or not all(math.isfinite(x) for x in (low, high, value))
            or low != 0 or not low <= value <= high or high <= 0):
        raise ValueError("Invalid volume control")
    return high, value / high


@dataclass
class Panel:
    service: str
    hwnd: int
    slider: object
    mute: object
    heart: object

    def read(self):
        if not self.slider or not volume_name(self.slider.CurrentName) or not self.slider.CurrentIsEnabled:
            raise ValueError("No matching volume control")
        rng = pattern(self.slider, "RangeValue")
        if not rng:
            raise ValueError("No range")
        _, fraction = slider_bounds(rng)
        label = norm(self.mute.CurrentName) if self.mute else ""
        return fraction, label in UNMUTE, label in (MUTE | UNMUTE)

    def adjust(self, value):
        self.read()
        rng = pattern(self.slider, "RangeValue")
        high, _ = slider_bounds(rng)
        rng.SetValue(high * max(0.0, min(1.0, value)))

    def toggle_mute(self):
        if not self.read()[2] or not invoke_button(self.mute):
            raise ValueError("Mute unavailable")

    def state(self):
        return like_state(self.service, self.heart)

    def add(self):
        if self.state() != "add":
            return False
        if invoke_button(self.heart):
            return True
        if self.service == YANDEX:
            legacy = pattern(self.heart, "LegacyIAccessible")
            if legacy and legacy.CurrentDefaultAction and self.state() == "add":
                legacy.DoDefaultAction()
                return True
        return False


def single(items):
    return items[0] if len(items) == 1 else None


class PlayerUI:
    def __init__(self):
        self.client = comtypes.CoCreateInstance(UIA.CUIAutomation._reg_clsid_, interface=UIA.IUIAutomation)
        self.walker = self.client.ControlViewWalker
        self.conditions = {}

    def elements(self, parent, *types, limit=90):
        if types not in self.conditions:
            cond = None
            for kind in types:
                term = self.client.CreatePropertyCondition(
                    UIA.UIA_ControlTypePropertyId, getattr(UIA, "UIA_" + kind + "ControlTypeId"))
                cond = self.client.CreateOrCondition(cond, term) if cond else term
            self.conditions[types] = cond
        result = parent.FindAll(UIA.TreeScope_Descendants, self.conditions[types])
        if result and result.Length <= limit:
            return [result.GetElement(i) for i in range(result.Length)]
        return []

    def roots(self, hwnd, exe):
        root = self.client.ElementFromHandle(hwnd)
        if exe == "spotify.exe":
            yield root, "Spotify"
        elif exe in YA_MUSIC:
            yield root, "Яндекс Музыка"
        elif exe in BROWSERS:
            for doc in self.elements(root, "Document", limit=12):
                if doc.CurrentIsOffscreen:
                    continue
                value = pattern(doc, "Value")
                if not value:
                    continue
                url = urlsplit(value.CurrentValue)
                if url.scheme != "https":
                    continue
                if url.hostname == "open.spotify.com":
                    yield doc, "Spotify"
                elif url.hostname in ("music.yandex.ru", "music.yandex.com", "music.yandex.kz",
                                      "music.yandex.by", "music.yandex.uz"):
                    yield doc, "Яндекс Музыка"

    @staticmethod
    def _transport(button, labels, ids, service):
        if norm(button.CurrentName) in labels:
            return True
        return service == YANDEX and (prop(button, "AutomationId") in ids
                                      or action_label(prop(button, "HelpText")) in labels)

    def panel(self, root, hwnd, service, track):
        sliders = self.elements(root, "Slider", limit=40)
        volumes = [el for el in sliders if volume_name(el.CurrentName)]
        if len(volumes) > 1:
            volumes = [el for el in volumes if not el.CurrentIsOffscreen and el.CurrentIsEnabled]
        volume = single(volumes)
        seek = single([el for el in sliders if norm(el.CurrentName) in {
            "изменение позиции трека", "управление таймкодом", "полоса перемотки", "прогресс воспроизведения",
            "позиция воспроизведения", "playback position", "seek", "progress bar"}
            or (service == YANDEX and prop(el, "AutomationId") == "miniplayerprogressslider")])
        anchor = volume or seek
        panel = self._from_anchor(root, anchor, hwnd, service, track) if anchor else None
        if service != YANDEX or (panel and panel.heart):
            return panel
        # Volume can live in a closed flyout. Start at the transport, NOT
        # at a heart in a playlist, and still require an exact track match.
        button = self._next_button(root)
        if not button:
            return panel
        other = self._from_anchor(root, button, hwnd, service, track)
        return other if other and other.heart else panel or other

    def _next_button(self, root):
        # Filter within UI Automation to avoid thousands of cross-process
        # property reads in a long list of songs.
        key = "next-transport"
        if key not in self.conditions:
            cond = self.client.CreatePropertyCondition(
                UIA.UIA_ControlTypePropertyId, UIA.UIA_ButtonControlTypeId)
            labels = self.client.CreatePropertyCondition(
                UIA.UIA_AutomationIdPropertyId, "NextButton")
            for label in sorted(NEXT):
                for prop_id in (UIA.UIA_NamePropertyId, UIA.UIA_HelpTextPropertyId):
                    term = self.client.CreatePropertyConditionEx(
                        prop_id, label, UIA.PropertyConditionFlags_IgnoreCase)
                    labels = self.client.CreateOrCondition(labels, term)
            self.conditions[key] = self.client.CreateAndCondition(cond, labels)
        result = root.FindAll(UIA.TreeScope_Descendants, self.conditions[key])
        if not result or result.Length > 6:
            return None
        candidates = [result.GetElement(i) for i in range(result.Length)]
        if len(candidates) > 1:
            candidates = [b for b in candidates if not b.CurrentIsOffscreen]
        return single(candidates)

    def _from_anchor(self, root, anchor, hwnd, service, track):
        group = anchor
        for _ in range(10):
            group = self.walker.GetParentElement(group)
            if (not group or group.CurrentControlType in (UIA.UIA_DocumentControlTypeId,
                    UIA.UIA_WindowControlTypeId, UIA.UIA_ListItemControlTypeId,
                    UIA.UIA_DataItemControlTypeId) or self.client.CompareElements(group, root)):
                break
            buttons = self.elements(group, "Button", "CheckBox", limit=36)
            if not any(self._transport(b, NEXT, {"nextbutton"}, service) for b in buttons):
                continue
            if not any(self._transport(b, PREV, {"previousbutton", "prevbutton"}, service)
                       for b in buttons):
                # Radio / My Wave can lack the back button.
                labels = {norm(b.CurrentName) for b in buttons}
                if not (service == YANDEX and labels & {"не нравится", "dislike", "дизлайк"}
                        and labels & {"пауза", "играть", "воспроизвести", "play", "pause"}):
                    continue
            names = {norm(el.CurrentName) for el in self.elements(group, "Text", "Hyperlink")}
            if service == YANDEX:
                names.update(norm(b.CurrentName) for b in buttons)
                for name in tuple(names):
                    for prefix in ("трек: ", "исполнитель: ", "track: ", "artist: "):
                        if name.startswith(prefix):
                            names.add(name[len(prefix):])
            if not is_track(names, track.title, track.artist):
                continue
            mute = single([el for el in buttons if norm(el.CurrentName) in MUTE | UNMUTE])
            heart = single([el for el in buttons if is_heart(service, el)])
            volume = single([el for el in self.elements(group, "Slider", limit=40)
                             if volume_name(el.CurrentName) and el.CurrentIsEnabled])
            return Panel(service, hwnd, volume, mute, heart)

    def find(self, track):
        names = players_for(track.app_id)
        if not names.intersection(YA_MUSIC | BROWSERS | {"spotify.exe"}) or not track.title:
            return None
        found = []
        for hwnd, exe in windows(names):
            with suppress(Exception):
                for root, service in self.roots(hwnd, exe):
                    item = self.panel(root, hwnd, service, track)
                    if item:
                        found.append(item)
        return single(found)
