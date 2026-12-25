import sys
import os
import re
import json
import subprocess
from urllib.parse import unquote
from PyQt6.QtCore import QUrl, Qt, QTimer
from PyQt6.QtGui import QColor, QShortcut, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QToolBar, QLineEdit, QPushButton,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QMessageBox, QTabWidget, QScrollArea, QGridLayout, QMenu, QGridLayout
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWebEngineCore import (
    QWebEngineProfile, QWebEnginePage, QWebEngineUrlRequestInterceptor, QWebEngineSettings
)

CONFIG_DIR = os.path.expanduser("~/.config/youssef-browser")
SESSION_FILE = os.path.join(CONFIG_DIR, "session.json")
PERMS_FILE = os.path.join(CONFIG_DIR, "permissions.json")
MAIN_PROFILE_DIR = os.path.join(CONFIG_DIR, "main_profile")
IG_PROFILE_DIR = os.path.join(CONFIG_DIR, "ig_mobile_profile")


def load_json(path, default):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# 1. مانع إعلانات خفيف جداً مدمج
class AdBlocker(QWebEngineUrlRequestInterceptor):
    BLOCKED_DOMAINS = (
        "doubleclick.net", "googlesyndication.com", "googleadservices.com",
        "adservice.google.com", "ads.youtube.com", "analytics.google.com",
        "connect.facebook.net", "pixel.facebook.com", "adnxs.com",
        "popads.net", "popcash.net", "propellerads.com", "taboola.com",
        "outbrain.com", "mgid.com", "exoclick.com", "juicyads.com",
        "scorecardresearch.com", "zedo.com", "advertising.com"
    )

    def interceptRequest(self, info):
        url = info.requestUrl().toString().lower()
        if any(domain in url for domain in self.BLOCKED_DOMAINS):
            info.block(True)


# صفحة مخصصة لمنع أخطاء intent:// ودعم الشاشة الكاملة وحفظ أذونات الإشعارات
class SafeWebPage(QWebEnginePage):
    def __init__(self, profile, parent, fullscreen_callback=None, notify_callback=None):
        super().__init__(profile, parent)
        self.fullscreen_callback = fullscreen_callback
        self.notify_callback = notify_callback
        self.featurePermissionRequested.connect(self.handle_permission)
        self.fullScreenRequested.connect(self.handle_fullscreen)

    def handle_permission(self, origin, feature):
        # الكاميرا والميكروفون مقبولين مباشرة وبلا سؤال
        if feature in (
            QWebEnginePage.Feature.MediaAudioCapture,
            QWebEnginePage.Feature.MediaVideoCapture,
            QWebEnginePage.Feature.MediaAudioVideoCapture,
        ):
            self.setFeaturePermission(origin, feature, QWebEnginePage.PermissionPolicy.PermissionGrantedByUser)
            return

        origin_key = origin.toString()
        feat_key = str(int(feature.value)) if hasattr(feature, "value") else str(feature)
        perms = load_json(PERMS_FILE, {})
        site_perms = perms.get(origin_key, {})

        if feat_key in site_perms:
            saved = site_perms[feat_key]
            policy = (
                QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
                if saved == "granted"
                else QWebEnginePage.PermissionPolicy.PermissionDeniedByUser
            )
            self.setFeaturePermission(origin, feature, policy)
            return

        names = {
            QWebEnginePage.Feature.Notifications: "إرسال الإشعارات",
            QWebEnginePage.Feature.Geolocation: "معرفة موقعك",
            QWebEnginePage.Feature.MediaAudioCapture: "استعمال الميكروفون",
            QWebEnginePage.Feature.MediaVideoCapture: "استعمال الكاميرا",
            QWebEnginePage.Feature.MediaAudioVideoCapture: "استعمال الكاميرا والميكروفون",
        }
        what = names.get(feature, "استعمال صلاحية خاصة (مثل تصوير الشاشة)")
        reply = QMessageBox.question(
            self.view(),
            "طلب إذن",
            f"هل تسمح لهذا الموقع بـ{what}؟\n{origin_key}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        policy = (
            QWebEnginePage.PermissionPolicy.PermissionGrantedByUser
            if reply == QMessageBox.StandardButton.Yes
            else QWebEnginePage.PermissionPolicy.PermissionDeniedByUser
        )
        self.setFeaturePermission(origin, feature, policy)

    def acceptNavigationRequest(self, url, nav_type, is_main_frame):
        scheme = url.scheme().lower()
        if scheme in ("http", "https", "data", "blob", "about", "file"):
            return True

        raw = url.toString()
        if raw.startswith("intent://"):
            match = re.search(r'S\.browser_fallback_url=([^;]+)', raw)
            if match:
                fallback = unquote(match.group(1))
                if fallback.startswith(("http://", "https://")):
                    self.setUrl(QUrl(fallback))
                    return False
            if "instagram.com" in raw:
                self.setUrl(QUrl("https://www.instagram.com/"))
        return False

    def handle_fullscreen(self, request):
        request.accept()
        if self.fullscreen_callback:
            self.fullscreen_callback(request.toggleOn())


# 2. فقاعة انستغرام العائمة (مثل ماسنجر الهاتف + عداد رسائل)
class FloatingBubble(QWidget):
    def __init__(self, mini_insta):
        super().__init__()
        self.mini_insta = mini_insta
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(72, 72)
        self.drag_pos = None
        self.moved = False

        self.btn = QLabel("IG", self)
        self.btn.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.btn.setFixedSize(56, 56)
        self.btn.move(6, 10)
        self.btn.setStyleSheet("""
            QLabel {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #E50914, stop:1 #8B0000);
                color: white;
                font-weight: bold;
                font-size: 16px;
                border-radius: 28px;
                border: 2px solid #FFFFFF;
            }
        """)

        self.badge = QLabel("", self)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedSize(22, 22)
        self.badge.move(46, 4)
        self.badge.setStyleSheet("""
            QLabel {
                background-color: #FF0033;
                color: white;
                font-weight: bold;
                font-size: 10px;
                border-radius: 11px;
                border: 2px solid #0F0F0F;
            }
        """)
        self.badge.hide()

        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.width() - 90, screen.height() - 120)

    def update_badge(self, count):
        if count > 0:
            self.badge.setText(str(count) if count < 100 else "99+")
            self.badge.show()
        else:
            self.badge.hide()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.moved = False

    def mouseMoveEvent(self, event):
        if self.drag_pos and event.buttons() == Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_pos)
            self.moved = True

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and not self.moved:
            if self.mini_insta.isVisible():
                self.mini_insta.hide()
            else:
                self.mini_insta.ensure_loaded()
                geo = self.geometry()
                x = max(10, geo.x() - 375)
                y = max(10, geo.y() - 560)
                self.mini_insta.move(x, y)
                self.mini_insta.show()
                self.mini_insta.raise_()
        self.drag_pos = None


class PhoneKeyboardWidget(QWidget):
    AR_ROWS = (
        ("ض", "ص", "ث", "ق", "ف", "غ", "ع", "ه", "خ", "ح", "ج", "د"),
        ("ش", "س", "ي", "ب", "ل", "ا", "ت", "ن", "م", "ك", "ط"),
        ("ئ", "ء", "ؤ", "ر", "لا", "ى", "ة", "و", "ز", "ظ"),
    )
    EN_ROWS = (
        ("q", "w", "e", "r", "t", "y", "u", "i", "o", "p"),
        ("a", "s", "d", "f", "g", "h", "j", "k", "l"),
        ("z", "x", "c", "v", "b", "n", "m"),
    )

    def __init__(self, on_key, parent=None):
        super().__init__(parent)
        self.on_key = on_key
        self.arabic_mode = True
        self.setStyleSheet("""
            QWidget { background-color: #101114; border-top: 1px solid #2A2A2A; }
            QPushButton {
                background-color: #1E2028; color: #FFFFFF;
                border: 1px solid #2F323D; border-radius: 6px;
                font-size: 13px; min-height: 32px; padding: 0 4px;
            }
            QPushButton:hover { background-color: #E50914; border-color: #FF4D5A; }
        """)
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(4, 4, 4, 4)
        self.main_layout.setSpacing(3)
        self.keys_container = QVBoxLayout()
        self.keys_container.setSpacing(3)
        self.main_layout.addLayout(self.keys_container)
        self.rebuild_keys()

    def clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                self.clear_layout(item.layout())

    def rebuild_keys(self):
        self.clear_layout(self.keys_container)
        rows = self.AR_ROWS if self.arabic_mode else self.EN_ROWS
        for row in rows:
            hl = QHBoxLayout()
            hl.setSpacing(3)
            for ch in row:
                btn = QPushButton(ch)
                btn.clicked.connect(lambda _c=False, t=ch: self.on_key(t))
                hl.addWidget(btn)
            self.keys_container.addLayout(hl)

        bottom = QHBoxLayout()
        bottom.setSpacing(3)

        lang_btn = QPushButton("EN" if self.arabic_mode else "ع")
        lang_btn.setFixedWidth(44)
        lang_btn.clicked.connect(self.toggle_lang)
        bottom.addWidget(lang_btn)

        space_btn = QPushButton("مسافة")
        space_btn.clicked.connect(lambda: self.on_key(" "))
        bottom.addWidget(space_btn, stretch=1)

        del_btn = QPushButton("⌫")
        del_btn.setFixedWidth(46)
        del_btn.clicked.connect(lambda: self.on_key("__BACKSPACE__"))
        bottom.addWidget(del_btn)

        send_btn = QPushButton("↵")
        send_btn.setFixedWidth(46)
        send_btn.setStyleSheet("background-color: #8B0000; border-color: #E50914; font-weight: bold;")
        send_btn.clicked.connect(lambda: self.on_key("__ENTER__"))
        bottom.addWidget(send_btn)

        self.keys_container.addLayout(bottom)


    def toggle_lang(self):
        self.arabic_mode = not self.arabic_mode
        self.rebuild_keys()



RECENT_EMOJI_FILE = os.path.expanduser("~/.config/youssef-browser/recent_emojis.json")

class EmojiPickerDialog(QWidget):
    CATEGORIES = (
        ("ابتسامات وأشخاص", (
            "😀", "😃", "😄", "😁", "😆", "😅", "🤣", "😂", "🙂", "🙃", "😉", "😊", "😇", "🥰", "😍", "🤩",
            "😘", "😗", "😚", "😙", "🥲", "😋", "😛", "😜", "🤪", "😝", "🤑", "🤗", "🤭", "🤫", "🤔", "🫡",
            "🤐", "🤨", "😐", "😑", "😶", "😏", "😒", "🙄", "😬", "😮‍💨", " lying".strip(), "😌", "😔", "😪", "🤤", "😴",
            "😷", "🤒", "🤕", "🤢", "🤮", "🤧", "🥵", "🥶", "🥴", "😵", "🤯", "🤠", "🥳", "😎", "🤓", "🧐",
            "😕", "😟", "🙁", "☹️", "😮", "😯", "😲", "😳", "🥺", "🥹", "😦", "😧", "😨", "😰", "😥", "😢",
            "😭", "😱", "😖", "😣", "😞", "😓", "😩", "😫", "🥱", "😤", "😡", "😠", "🤬", "😈", "👿", "💀",
            "💩", "🤡", "👻", "👽", "👾", "🤖", "🤷", "🤦", "🙆", "🙅", "🙋", "🙇", "🧏", "💆", "💇", "🚶"
        )),
        ("قلوب وأيدي وتفاعلات", (
            "❤️", "🧡", "💛", "💚", "💙", "💜", "🖤", "🤍", "🤎", "💔", "❤️‍🔥", "❤️‍🩹", "💕", "💞", "💓", "💗",
            "💖", "💘", "💝", "💟", "🫶", "👍", "👎", "👌", "🤌", "🤏", "✌️", "🤞", "🤟", "🤘", "🤙", "👈",
            "👉", "👆", "👇", "☝️", "✋", "🤚", "🖐️", "🖖", "👋", "🤚", "💪", "🙏", "👏", "🙌", "🤝", "✍️"
        )),
        ("رموز وأشياء وأنشطة", (
            "🔥", "💯", "✨", "🌟", "💫", "💥", "💢", "💦", "💨", "🎉", "🎊", "🎈", "🎁", "🏆", "🥇", "⚽",
            "🎮", "🎧", "🎤", "🎬", "📱", "💻", "⚡", "☀️", "🌙", "⭐", "🌈", "☕", "🍕", "🍔", "🍟", "🍰",
            "🚀", "📌", "📍", "🔔", "💬", "💭", "✅", "❌", "⚠️", "❓", "❗", "🔒", "🔑", "🎵", "📸", "💎", "👑"
        )),
    )

    def __init__(self, on_pick, parent=None):
        super().__init__(parent)
        self.on_pick = on_pick
        self.setWindowFlags(Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.resize(390, 360)
        self.setStyleSheet("""
            QWidget {
                background-color: #18191C;
                color: #F3F4F6;
                border: 1px solid #2D2F36;
                border-radius: 12px;
            }
            QLineEdit {
                background-color: #25272C;
                color: #FFFFFF;
                border: 1px solid #3A3D45;
                border-radius: 10px;
                padding: 7px 12px;
                font-size: 13px;
            }
            QLabel {
                border: none;
                background: transparent;
                color: #B8BCC6;
                font-size: 12px;
                font-weight: bold;
                padding-top: 6px;
            }
            QPushButton {
                background-color: transparent;
                border: none;
                border-radius: 8px;
                font-size: 22px;
                padding: 0;
            }
            QPushButton:hover {
                background-color: #2C2F36;
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        self.search = QLineEdit(self)
        self.search.setPlaceholderText("🔍 بحث عن رمز تعبيري")
        self.search.textChanged.connect(self.rebuild)
        layout.addWidget(self.search)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        layout.addWidget(self.scroll)

        self.rebuild("")

    def load_recent(self):
        try:
            if os.path.exists(RECENT_EMOJI_FILE):
                with open(RECENT_EMOJI_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return [e for e in data if isinstance(e, str)][:16]
        except Exception:
            pass
        return ["🥹", "🙂", "🤷", "🙆", "🥲", "😘", "❤️‍🔥", "😂"]

    def save_recent(self, emoji):
        recent = [e for e in self.load_recent() if e != emoji]
        recent.insert(0, emoji)
        recent = recent[:16]
        os.makedirs(os.path.dirname(RECENT_EMOJI_FILE), exist_ok=True)
        with open(RECENT_EMOJI_FILE, "w", encoding="utf-8") as f:
            json.dump(recent, f, ensure_ascii=False)

    def add_section(self, parent_layout, title, emojis):
        if not emojis:
            return
        lbl = QLabel(title)
        parent_layout.addWidget(lbl)
        grid = QGridLayout()
        grid.setSpacing(2)
        cols = 8
        for idx, emo in enumerate(emojis):
            if not emo:
                continue
            btn = QPushButton(emo)
            btn.setFixedSize(42, 40)
            btn.clicked.connect(lambda _c=False, e=emo: self.pick(e))
            grid.addWidget(btn, idx // cols, idx % cols)
        parent_layout.addLayout(grid)

    def rebuild(self, query):
        q = (query or "").strip().lower()
        container = QWidget()
        vbox = QVBoxLayout(container)
        vbox.setContentsMargins(2, 2, 2, 6)
        vbox.setSpacing(4)

        if not q:
            self.add_section(vbox, "المستخدم مؤخراً", self.load_recent())
            for title, items in self.CATEGORIES:
                self.add_section(vbox, title, items)
        else:
            matches = []
            for _, items in self.CATEGORIES:
                for emo in items:
                    if q in emo.lower() and emo not in matches:
                        matches.append(emo)
            self.add_section(vbox, "نتائج البحث", matches or ["😀", "😂", "❤️", "🔥"])

        vbox.addStretch()
        self.scroll.setWidget(container)

    def pick(self, emoji):
        self.save_recent(emoji)
        if self.on_pick:
            self.on_pick(emoji)

# 3. نافذة انستغرام بوضع الهاتف الكامل مع كيبورد هاتف وإيموجيات
class MiniInstagramWindow(QWidget):
    MOBILE_UA = (
        "Mozilla/5.0 (Linux; Android 13; SM-G998B) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Mobile Safari/537.36"
    )

    def __init__(self, bubble_callback):
        super().__init__()
        self.bubble_callback = bubble_callback
        self.loaded = False
        self.setWindowFlags(
            Qt.WindowType.WindowStaysOnTopHint |
            Qt.WindowType.Tool
        )
        self.setWindowTitle("IG Mobile")
        self.resize(390, 680)
        self.setStyleSheet("background-color: #0F0F0F; color: white;")

        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(0)

        self.top_bar = QWidget()
        self.top_bar.setFixedHeight(32)
        self.top_bar.setStyleSheet("background-color: #101114; border-bottom: 1px solid #2A2A2A;")
        bar_layout = QHBoxLayout(self.top_bar)
        bar_layout.setContentsMargins(8, 0, 4, 0)

        title = QLabel("IG Mobile")
        title.setStyleSheet("color: #E50914; font-weight: bold; font-size: 12px;")
        bar_layout.addWidget(title)
        bar_layout.addStretch()

        home_btn = QPushButton("⌂")
        home_btn.setToolTip("الرئيسية والستوريات")
        home_btn.setFixedSize(28, 24)
        home_btn.clicked.connect(lambda: self.view.setUrl(QUrl("https://www.instagram.com/")) if self.loaded else None)
        bar_layout.addWidget(home_btn)

        dm_btn = QPushButton("✉")
        dm_btn.setToolTip("الرسائل")
        dm_btn.setFixedSize(28, 24)
        dm_btn.clicked.connect(lambda: self.view.setUrl(QUrl("https://www.instagram.com/direct/inbox/")) if self.loaded else None)
        bar_layout.addWidget(dm_btn)

        kb_btn = QPushButton("⌨")
        kb_btn.setToolTip("كيبورد الهاتف")
        kb_btn.setFixedSize(28, 24)
        kb_btn.clicked.connect(self.toggle_keyboard)
        bar_layout.addWidget(kb_btn)

        emo_btn = QPushButton("😀")
        emo_btn.setToolTip("الرموز التعبيرية")
        emo_btn.setFixedSize(28, 24)
        emo_btn.clicked.connect(self.open_emoji_dialog)
        bar_layout.addWidget(emo_btn)


        full_btn = QPushButton("⛶")
        full_btn.setToolTip("شاشة كاملة داخل المربع")
        full_btn.setFixedSize(28, 24)
        full_btn.clicked.connect(self.toggle_compact)
        bar_layout.addWidget(full_btn)

        close_btn = QPushButton("–")
        close_btn.setFixedSize(28, 24)
        close_btn.clicked.connect(self.hide)
        bar_layout.addWidget(close_btn)

        for b in (home_btn, dm_btn, kb_btn, emo_btn, full_btn, close_btn):
            b.setStyleSheet("""
                QPushButton { background: transparent; color: #DDD; border: none; font-size: 13px; border-radius: 4px; }
                QPushButton:hover { background: #E50914; color: white; }
            """)

        self.layout.addWidget(self.top_bar)

        os.makedirs(os.path.join(IG_PROFILE_DIR, "storage"), exist_ok=True)
        os.makedirs(os.path.join(IG_PROFILE_DIR, "cache"), exist_ok=True)

        self.mobile_profile = QWebEngineProfile("IGMobileProfile", self)
        self.mobile_profile.setPersistentStoragePath(os.path.join(IG_PROFILE_DIR, "storage"))
        self.mobile_profile.setCachePath(os.path.join(IG_PROFILE_DIR, "cache"))
        self.mobile_profile.setHttpUserAgent(self.MOBILE_UA)
        self.mobile_profile.setUrlRequestInterceptor(AdBlocker())
        self.mobile_profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)

        self.view = QWebEngineView()
        self.page = SafeWebPage(self.mobile_profile, self.view)
        self.page.setBackgroundColor(QColor("#0F0F0F"))
        self.view.setPage(self.page)
        self.view.titleChanged.connect(self.check_unread_messages)
        self.layout.addWidget(self.view)

        self.keyboard = PhoneKeyboardWidget(self.handle_key_input, self)
        self.keyboard.hide()
        self.layout.addWidget(self.keyboard)


    def toggle_keyboard(self):
        if self.keyboard.isVisible():
            self.keyboard.hide()
        else:
            self.keyboard.show()

    def open_ig_emojis(self):
        menu = EmojiPickerMenu(lambda e: self.handle_key_input(e), self)
        pos = self.mapToGlobal(self.top_bar.rect().bottomRight())
        menu.exec(pos)

    def inject_ios_emoji_css(self):
        return

    def handle_key_input(self, token):
        if not self.loaded:
            return
        if token == "__BACKSPACE__":
            js = """
            (function() {
                const el = document.activeElement;
                if (!el) return;
                if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
                    const s = el.selectionStart ?? el.value.length;
                    const e = el.selectionEnd ?? el.value.length;
                    if (s !== e) {
                        el.value = el.value.slice(0, s) + el.value.slice(e);
                        el.selectionStart = el.selectionEnd = s;
                    } else if (s > 0) {
                        el.value = el.value.slice(0, s - 1) + el.value.slice(s);
                        el.selectionStart = el.selectionEnd = s - 1;
                    }
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                } else if (el.isContentEditable) {
                    document.execCommand('delete', false, null);
                }
            })();
            """
            self.view.page().runJavaScript(js)
            return
        if token == "__ENTER__":
            js = """
            (function() {
                const el = document.activeElement;
                if (!el) return;
                const ev = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true });
                el.dispatchEvent(ev);
                if (el.form) el.form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
            })();
            """
            self.view.page().runJavaScript(js)
            return

        js = f"""
        (function() {{
            const el = document.activeElement;
            const text = {token!r};
            if (!el) return;
            if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {{
                const s = el.selectionStart ?? el.value.length;
                const e = el.selectionEnd ?? el.value.length;
                el.value = el.value.slice(0, s) + text + el.value.slice(e);
                el.selectionStart = el.selectionEnd = s + text.length;
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
            }} else if (el.isContentEditable) {{
                document.execCommand('insertText', false, text);
            }}
        }})();
        """
        self.view.page().runJavaScript(js)

    def open_emoji_dialog(self):
        dlg = EmojiPickerDialog(lambda e: self.handle_key_input(e), self)
        pos = self.mapToGlobal(self.top_bar.rect().bottomRight())
        dlg.move(max(10, pos.x() - dlg.width()), max(10, pos.y()))
        dlg.show()

    def ensure_loaded(self):
        if not self.loaded:
            self.view.setUrl(QUrl("https://www.instagram.com/"))
            self.loaded = True

    def toggle_compact(self):
        frameless = bool(self.windowFlags() & Qt.WindowType.FramelessWindowHint)
        flags = Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        if not frameless:
            flags |= Qt.WindowType.FramelessWindowHint
        self.setWindowFlags(flags)
        self.show()

    def check_unread_messages(self, title):
        match = re.search(r'\((\d+)\)', title)
        self.bubble_callback(int(match.group(1)) if match else 0)



# 4. المتصفح الرئيسي متعدد التبويبات
class YoussefBrowser(QMainWindow):
    def __init__(self, start_url="https://www.google.com", app_mode=False):
        super().__init__()
        self.app_mode = app_mode
        self.saved_session = self.load_session_file()
        self.setWindowTitle("Youssef Browser")
        self.resize(1120, 720)
        self.setStyleSheet("""
            QMainWindow, QWidget { background-color: #0F0F0F; color: #FFFFFF; }
            QToolBar { background-color: #101114; border-bottom: 1px solid #222; padding: 3px; spacing: 5px; }
            QLineEdit {
                background-color: #1C1D22; color: #FFFFFF;
                border: 1px solid #333; border-radius: 10px;
                padding: 4px 12px; font-size: 13px;
            }
            QLineEdit:focus { border: 1px solid #E50914; }
            QPushButton {
                background-color: #1C1D22; color: #FFFFFF;
                border: 1px solid #333; border-radius: 7px;
                padding: 4px 9px; font-size: 12px;
            }
            QPushButton:hover { background-color: #E50914; border-color: #E50914; }
            QTabWidget::pane { border: none; }
            QTabBar::tab {
                background-color: #15161A; color: #AAA;
                padding: 6px 14px; margin-right: 2px;
                border-top-left-radius: 6px; border-top-right-radius: 6px;
                font-size: 12px; max-width: 180px;
            }
            QTabBar::tab:selected {
                background-color: #1F2026; color: #FFFFFF;
                border-bottom: 2px solid #E50914;
            }
            QTabBar::tab:hover { background-color: #25262E; }
        """)

        os.makedirs(os.path.join(MAIN_PROFILE_DIR, "storage"), exist_ok=True)
        os.makedirs(os.path.join(MAIN_PROFILE_DIR, "cache"), exist_ok=True)

        self.profile = QWebEngineProfile("YoussefMainProfile", self)
        self.profile.setPersistentStoragePath(os.path.join(MAIN_PROFILE_DIR, "storage"))
        self.profile.setCachePath(os.path.join(MAIN_PROFILE_DIR, "cache"))
        self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        self.adblocker = AdBlocker()
        self.profile.setUrlRequestInterceptor(self.adblocker)

        settings = self.profile.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.ScrollAnimatorEnabled, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FullScreenSupportEnabled, True)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.setTabsClosable(True)
        self.tabs.tabCloseRequested.connect(self.close_current_tab)
        self.tabs.currentChanged.connect(self.current_tab_changed)
        self.setCentralWidget(self.tabs)

        self.mini_insta = MiniInstagramWindow(self.on_unread_changed)
        self.bubble = FloatingBubble(self.mini_insta)

        self.nav = None
        self.restore_btn = None
        if not app_mode:
            self.setup_toolbar()

        QShortcut(QKeySequence("F11"), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence("Escape"), self, activated=self.exit_fullscreen)

        self.add_new_tab(QUrl(start_url), "الرئيسية")
        self.refresh_restore_button()

    def load_session_file(self):
        data = load_json(SESSION_FILE, None)
        if isinstance(data, dict) and data.get("tabs"):
            return data
        return None

    def save_session_file(self):
        if self.app_mode:
            return
        urls = []
        for i in range(self.tabs.count()):
            b = self.tabs.widget(i)
            if isinstance(b, QWebEngineView):
                url = b.url().toString().strip()
                if url and url != "about:blank":
                    urls.append({"url": url, "title": self.tabs.tabText(i)})
        if not urls:
            return
        payload = {
            "active_index": min(max(self.tabs.currentIndex(), 0), len(urls) - 1),
            "tabs": urls
        }
        save_json(SESSION_FILE, payload)
        self.saved_session = payload

    def refresh_restore_button(self):
        if not self.restore_btn:
            return
        has_tabs = bool(self.saved_session and self.saved_session.get("tabs"))
        self.restore_btn.setVisible(has_tabs)

    def restore_previous_session(self):
        if not self.saved_session or not self.saved_session.get("tabs"):
            return
        tabs_data = self.saved_session["tabs"]
        active_index = self.saved_session.get("active_index", 0)

        while self.tabs.count() > 0:
            w = self.tabs.widget(0)
            self.tabs.removeTab(0)
            w.deleteLater()

        for item in tabs_data:
            url = item.get("url", "https://www.google.com")
            title = item.get("title", "تبويب")
            self.add_new_tab(QUrl(url), title)

        if 0 <= active_index < self.tabs.count():
            self.tabs.setCurrentIndex(active_index)

        self.restore_btn.setVisible(False)

    def set_fullscreen_state(self, enable):
        if enable:
            self.showFullScreen()
            if self.nav:
                self.nav.hide()
            self.tabs.tabBar().hide()
        else:
            self.showNormal()
            if self.nav:
                self.nav.show()
            if not self.app_mode:
                self.tabs.tabBar().show()

    def toggle_fullscreen(self):
        self.set_fullscreen_state(not self.isFullScreen())

    def exit_fullscreen(self):
        if self.isFullScreen():
            self.set_fullscreen_state(False)

    def on_unread_changed(self, count):
        if self.bubble:
            self.bubble.update_badge(count)

    def setup_toolbar(self):
        self.nav = QToolBar("Navigation")
        self.nav.setMovable(False)
        self.addToolBar(self.nav)

        back_btn = QPushButton("◀")
        back_btn.clicked.connect(lambda: self.current_browser().back())
        self.nav.addWidget(back_btn)

        fwd_btn = QPushButton("▶")
        fwd_btn.clicked.connect(lambda: self.current_browser().forward())
        self.nav.addWidget(fwd_btn)

        reload_btn = QPushButton("↻")
        reload_btn.clicked.connect(lambda: self.current_browser().reload())
        self.nav.addWidget(reload_btn)

        new_tab_btn = QPushButton("＋")
        new_tab_btn.setToolTip("تبويب جديد")
        new_tab_btn.clicked.connect(lambda: self.add_new_tab(QUrl("https://www.google.com"), "تبويب جديد"))
        self.nav.addWidget(new_tab_btn)

        self.restore_btn = QPushButton("↺ استرجاع")
        self.restore_btn.setToolTip("استرجاع آخر التبويبات التي كنت عليها")
        self.restore_btn.setStyleSheet("""
            QPushButton { background-color: #B91C1C; border: 1px solid #F87171; font-weight: bold; }
            QPushButton:hover { background-color: #EF4444; }
        """)
        self.restore_btn.clicked.connect(self.restore_previous_session)
        self.restore_btn.hide()
        self.nav.addWidget(self.restore_btn)

        self.url_bar = QLineEdit()
        self.url_bar.setPlaceholderText("أدخل رابط الموقع أو ابحث...")
        self.url_bar.returnPressed.connect(self.navigate_to_url)
        self.nav.addWidget(self.url_bar)


        self.insta_btn = QPushButton("💬 انستا عائم")
        self.insta_btn.setStyleSheet("""
            QPushButton { background-color: #8B0000; border: 1px solid #E50914; font-weight: bold; }
            QPushButton:hover { background-color: #E50914; }
        """)
        self.insta_btn.clicked.connect(self.toggle_insta_bubble)
        self.nav.addWidget(self.insta_btn)

        shortcut_btn = QPushButton("➕ اختصار")
        shortcut_btn.clicked.connect(self.create_desktop_shortcut)
        self.nav.addWidget(shortcut_btn)

        fs_btn = QPushButton("⛶")
        fs_btn.setToolTip("شاشة كاملة (F11)")
        fs_btn.clicked.connect(self.toggle_fullscreen)
        self.nav.addWidget(fs_btn)

    def add_new_tab(self, qurl=None, label="جديد"):
        if qurl is None:
            qurl = QUrl("https://www.google.com")
        browser = QWebEngineView()
        page = SafeWebPage(self.profile, browser, fullscreen_callback=self.set_fullscreen_state)
        page.setBackgroundColor(QColor("#0F0F0F"))
        browser.setPage(page)
        browser.setUrl(qurl)
        i = self.tabs.addTab(browser, label)
        self.tabs.setCurrentIndex(i)

        browser.urlChanged.connect(lambda q, b=browser: self.update_urlbar(q, b))
        browser.titleChanged.connect(lambda t, b=browser: self.update_tab_title(t, b))
        self.save_session_file()

    def current_browser(self):
        return self.tabs.currentWidget()

    def close_current_tab(self, i):
        if self.tabs.count() < 2:
            return
        widget = self.tabs.widget(i)
        self.tabs.removeTab(i)
        widget.deleteLater()
        self.save_session_file()

    def current_tab_changed(self, i):
        b = self.current_browser()
        if b and hasattr(self, 'url_bar'):
            self.url_bar.setText(b.url().toString())
        self.save_session_file()

    def update_urlbar(self, q, browser):
        if browser == self.current_browser() and hasattr(self, 'url_bar'):
            self.url_bar.setText(q.toString())
        self.save_session_file()

    def update_tab_title(self, title, browser):
        idx = self.tabs.indexOf(browser)
        if idx != -1:
            short = (title[:18] + "..") if len(title) > 20 else title
            self.tabs.setTabText(idx, short or "موقع")
            if browser == self.current_browser():
                self.setWindowTitle(f"{title} - Youssef Browser")

    def navigate_to_url(self):
        text = self.url_bar.text().strip()
        if not text:
            return
        if not text.startswith(("http://", "https://")):
            if "." in text and " " not in text:
                text = "https://" + text
            else:
                text = f"https://www.google.com/search?q={text}"
        self.current_browser().setUrl(QUrl(text))

    def toggle_insta_bubble(self):
        if self.bubble.isVisible():
            self.bubble.hide()
            self.mini_insta.hide()
        else:
            self.bubble.show()
            self.bubble.raise_()

    def create_desktop_shortcut(self):
        b = self.current_browser()
        url = b.url().toString()
        title = b.title() or "WebApp"
        safe_name = re.sub(r'[^a-zA-Z0-9_\u0600-\u06FF-]', '_', title)[:25].strip('_') or "WebApp"
        if sys.platform == "win32":
            args = f'--app "{url}"'
            if not getattr(sys, "frozen", False):
                args = f'"{os.path.abspath(__file__)}" {args}'
            ps = ("$p=Join-Path ([Environment]::GetFolderPath('Desktop')) ($env:SC_NAME+'.lnk');"
                  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($p);"
                  "$s.TargetPath=$env:SC_TARGET;$s.Arguments=$env:SC_ARGS;$s.Save()")
            env = dict(os.environ, SC_NAME=safe_name, SC_TARGET=sys.executable, SC_ARGS=args)
            result = subprocess.run(["powershell", "-NoProfile", "-Command", ps], env=env,
                                    creationflags=subprocess.CREATE_NO_WINDOW)
            if result.returncode == 0:
                QMessageBox.information(self, "تم", "تم إنشاء الاختصار على سطح المكتب")
            else:
                QMessageBox.warning(self, "خطأ", "تعذر إنشاء الاختصار")
            return
        desktop_dir = os.path.expanduser("~/Desktop")
        os.makedirs(desktop_dir, exist_ok=True)
        shortcut_path = os.path.join(desktop_dir, f"{safe_name}.desktop")

        script_path = os.path.abspath(__file__)
        content = f"""[Desktop Entry]
Type=Application
Name={title[:30]}
Exec=bash -c 'exec -a "YoussefBrowser" python3 "{script_path}" --app "{url}"'
Icon=applications-internet
Terminal=false
Categories=Network;WebBrowser;
StartupWMClass=YoussefBrowser
"""
        with open(shortcut_path, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(shortcut_path, 0o755)
        QMessageBox.information(self, "تم إنشاء الاختصار", f"تم إنشاء الاختصار بنجاح على سطح المكتب:\n{safe_name}.desktop")

    def closeEvent(self, event):
        self.save_session_file()
        self.bubble.close()
        self.mini_insta.close()
        try:
            self.profile.deleteLater()
            self.mini_insta.mobile_profile.deleteLater()
        except Exception:
            pass
        super().closeEvent(event)


if __name__ == "__main__":
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = "--disable-background-networking --disable-sync --no-first-run --disable-extensions --class=YoussefBrowser"
    app = QApplication(sys.argv)
    app.setApplicationName("Youssef Browser")
    app.setDesktopFileName("YoussefBrowser")

    start_url = "https://www.google.com"
    app_mode = False
    if "--app" in sys.argv:
        idx = sys.argv.index("--app")
        if idx + 1 < len(sys.argv):
            start_url = sys.argv[idx + 1]
            app_mode = True
    window = YoussefBrowser(start_url=start_url, app_mode=app_mode)
    window.show()
    sys.exit(app.exec())
