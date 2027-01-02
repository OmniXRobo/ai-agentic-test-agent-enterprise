"""23.16.0: the voice command registry of pages, built from the application's own navigation.

Before 23.16.0 the pages a voice command could open were a separate hand-written list (intents.PAGES), which fell
behind the menu: "open scheduled runs" was not in it and was sent to the local AI (and "runs" opened Execution
History instead). Now every route of the navigation menu (``web/js/app.js``, the ``NAV`` table the sidebar is drawn
from) is read when the application starts, and its menu title becomes a spoken name automatically. The hand-written
aliases ("home", "bugs", ...) and the Arabic names below only add more ways of saying a page; a page added to the menu
later can be opened by voice without touching this file.

Standard library only.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

APP_JS = Path(__file__).resolve().parents[2] / "web" / "js" / "app.js"

_GROUP = re.compile(r'\[\s*"([^"]+)"\s*,\s*\[')
_ITEM = re.compile(r'\[\s*"([a-z0-9][a-z0-9-]*)"\s*,\s*"([^"]+)"\s*,')


@lru_cache(maxsize=4)
def menu(path: str | None = None) -> tuple[tuple[str, str, str], ...]:
    """(route, title, group) for every entry of the navigation menu, in menu order. Empty if app.js is missing."""
    p = Path(path) if path else APP_JS
    try:
        src = p.read_text(encoding="utf-8")
    except OSError:
        return ()
    start = src.find("const NAV = [")
    if start < 0:
        return ()
    end = src.find("\n];", start)
    body = src[start:end if end > 0 else len(src)]
    out: list[tuple[str, str, str]] = []
    group = ""
    pos = 0
    while True:
        g = _GROUP.search(body, pos)
        i = _ITEM.search(body, pos)
        if not g and not i:
            break
        if g and (not i or g.start() < i.start()):
            group = g.group(1)
            pos = g.end()
            continue
        assert i is not None
        out.append((i.group(1), i.group(2), group))
        pos = i.end()
    return tuple(out)


def spoken_title(title: str) -> str:
    """'AI-Driven Automation' -> 'ai driven automation'; 'Email / SMTP' -> 'email smtp'; '(fields)' dropped."""
    t = re.sub(r"\([^)]*\)", " ", title.lower())
    t = t.replace("&", " and ").replace("-", " ").replace("/", " ")
    return re.sub(r"[^a-z0-9 ]+", " ", re.sub(r"\s+", " ", t)).strip()


# Arabic names of the pages (Modern Standard and Gulf usage, plus the English word written in Arabic letters, which
# is how many testers say it). Matching ignores diacritics, hamza / alef forms, ة / ه and ى / ي, and a leading ال.
ARABIC: dict[str, tuple[str, ...]] = {
    "command-center": ("مركز القيادة الصوتي", "مركز الأوامر الصوتية", "مركز القيادة", "مركز الاوامر", "الأوامر الصوتية",
                       "كوماند سنتر"),
    "dashboard": ("لوحة التحكم", "لوحة القيادة", "لوحة المعلومات", "الداشبورد", "داشبورد", "الرئيسية", "الصفحة الرئيسية"),
    "workflow": ("سير عمل الوكلاء", "سير العمل", "مسار عمل الوكلاء", "الوكلاء", "ورك فلو", "اجنت ورك فلو"),
    "notifications": ("الإشعارات", "الاشعارات", "التنبيهات", "الإخطارات", "النوتيفيكيشن"),
    "history": ("سجل التنفيذ", "سجل التشغيل", "تاريخ التنفيذ", "السجل", "الهستوري"),
    "tfs-explorer": ("مستكشف تي إف إس", "مستكشف TFS", "عناصر العمل", "مستكشف"),
    "user-stories": ("قصص المستخدم", "قصص المستخدمين", "اليوزر ستوري", "يوزر ستوريز"),
    "test-design": ("تصميم الاختبار بالذكاء الاصطناعي", "تصميم الاختبارات", "تصميم الاختبار"),
    "requirement-qa": ("ضمان الجودة المبني على المتطلبات", "اختبار المتطلبات", "تحليل المتطلبات", "تغطية المتطلبات"),
    "acceptance-criteria": ("معايير القبول", "شروط القبول"),
    "test-plans": ("خطط الاختبار", "خطة الاختبار", "خطط الاختبارات", "تست بلان", "تست بلانز"),
    "test-suites": ("مجموعات الاختبار", "حزم الاختبار", "مجموعة الاختبار", "تست سويت", "تست سويتس"),
    "test-cases": ("حالات الاختبار", "حالة الاختبار", "حالات الاختبارات", "تست كيس", "تست كيسز", "تست كيسس"),
    "test-data": ("بيانات الاختبار", "بيانات الاختبارات", "تست داتا"),
    "ai-automation": ("الأتمتة بالذكاء الاصطناعي", "الاتمتة بالذكاء الاصطناعي", "أتمتة الذكاء الاصطناعي"),
    "guided-automation": ("أتمتة المتصفح الموجهة", "اتمتة المتصفح", "تسجيل المتصفح", "المسجل", "أتمتة المتصفح"),
    "guided-testing": ("مسجل بلاي رايت", "الاختبار الموجه في المتصفح", "الاختبار اليدوي الموجه", "تسجيل الاختبار اليدوي"),
    "discovery": ("اكتشاف التطبيق", "استكشاف التطبيق", "الاكتشاف"),
    "hybrid-automation": ("الأتمتة الهجينة", "الاتمتة الهجينة", "الاختبار الهجين"),
    "api-testing": ("اختبار واجهات برمجة التطبيقات", "اختبار واجهات البرمجة", "اختبار الواجهات البرمجية",
                    "اختبار API", "اختبار الـ API", "اي بي اي", "ايه بي اي"),
    "scheduled-runs": ("التشغيلات المجدولة", "التشغيل المجدول", "المهام المجدولة", "الجدولة", "الاختبارات المجدولة"),
    "perf-scenarios": ("سيناريوهات الأداء", "سيناريوهات الاداء"),
    "perf-plans": ("خطط اختبار الأداء", "خطط اختبار الاداء", "خطط الأداء"),
    "perf-data": ("بيانات اختبار الأداء", "بيانات الاداء"),
    "perf-load": ("اختبارات التحميل", "اختبار التحميل", "اختبار الحمل"),
    "perf-stress": ("اختبارات الإجهاد", "اختبار الاجهاد", "اختبار الضغط"),
    "perf-spike": ("اختبارات الذروة", "اختبار الذروة"),
    "perf-soak": ("اختبارات التحمل", "اختبار التحمل"),
    "perf-live": ("اللوحة المباشرة", "لوحة الأداء المباشرة", "المراقبة المباشرة"),
    "perf-schedules": ("جداول الأداء", "جدولة الأداء"),
    "perf-results": ("نتائج الأداء", "نتائج الاداء"),
    "perf-defects": ("عيوب الأداء", "عيوب الاداء"),
    "ai-agent": ("مشغل سير العمل", "الوكيل الذكي", "وكيل الذكاء الاصطناعي", "المساعد الذكي"),
    "sec-assessment": ("تقييم الأمان", "تقييم الامان", "اختبار الأمان", "اختبار الامان"),
    "sec-discovery": ("اكتشاف الأمان", "اكتشاف التطبيقات الأمني"),
    "sec-scanning": ("فحص الثغرات", "الفحص الأمني", "فحص امني"),
    "sec-scenarios": ("سيناريوهات الأمان", "سيناريوهات الامان"),
    "sec-findings": ("نتائج الأمان", "الثغرات الأمنية", "الثغرات"),
    "sec-regression": ("الانحدار الأمني", "اعادة اختبار الأمان"),
    "sec-reports": ("تقارير الأمان", "تقارير الامان"),
    "sec-preferences": ("إعدادات الأمان", "اعدادات الامان"),
    "integration-comparison": ("مقارنة التكامل", "مقارنة البيانات", "مقارنة الأنظمة", "مقارنة التكامل بين الأنظمة"),
    "fuse-testing": ("اختبار فيوز", "ريد هات فيوز"),
    "activemq-testing": ("اختبار أكتيف إم كيو", "اكتيف ام كيو", "وسيط الرسائل"),
    "defects": ("العيوب", "الأخطاء", "الاخطاء", "الديفكتس", "البقز"),
    "defect-review": ("مراجعة العيوب", "مراجعة الأخطاء"),
    "reports": ("التقارير", "تقارير"),
    "analytics": ("التحليلات", "تحليلات الجودة"),
    "setup": ("الإعداد الأول", "الاعداد الاولي"),
    "settings": ("الإعدادات", "الاعدادات", "التفضيلات", "السيتنغ"),
    "tfs-settings": ("اتصال تي إف إس", "إعدادات TFS", "اعدادات تي اف اس"),
    "tfs-integration": ("تكامل تي إف إس", "حقول TFS"),
    "browser-manager": ("مدير المتصفح", "مدير المتصفحات", "إدارة المتصفح"),
    "aura": ("ذاكرة التعلم", "اورا"),
    "ai-settings": ("إعدادات الذكاء الاصطناعي", "اعدادات الذكاء الاصطناعي", "الذكاء الاصطناعي المحلي"),
    "app-credentials": ("بيانات الدخول", "بيانات اعتماد التطبيقات", "كلمات المرور"),
    "email-settings": ("إعدادات البريد", "اعدادات البريد", "البريد الإلكتروني"),
    "voice": ("إعدادات الصوت", "اعدادات الصوت", "الأوامر الصوتية والوكيل"),
    "users": ("المستخدمين", "المستخدمون", "إدارة المستخدمين"),
}

# A few spoken English names a menu title does not contain.
EXTRA_EN: dict[str, tuple[str, ...]] = {
    "scheduled-runs": ("scheduled runs", "schedules", "scheduled tests", "schedule runs", "scheduler"),
    "browser-manager": ("browser manager", "browsers"),
    "perf-live": ("live dashboard", "performance live dashboard", "live performance"),
    "perf-schedules": ("performance schedules",),
    "perf-data": ("performance test data", "performance data"),
    "tfs-integration": ("tfs integration", "tfs fields"),
    "aura": ("aura", "learning memory", "aura memory"),
    "users": ("users", "user management", "network access"),
    "setup": ("first run setup", "setup"),
    "ai-settings": ("ai runtime",),
}
