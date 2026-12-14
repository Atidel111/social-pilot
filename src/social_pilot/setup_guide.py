"""Guided per-platform account setup.

Create channels and accounts on the platform. This module stores local, bilingual
progress; the separate YouTube setup command can apply supported metadata after
an operator has created or selected a channel.
"""
from __future__ import annotations

from .queue import Queue

# Each step: (title_en, title_ar). Steps with "pin:" expect the operator to copy
# the verified account identifier into .env afterwards.
STEPS: dict[str, list[tuple[str, str]]] = {
    "youtube": [
        ("Open youtube.com with your Google account and create a channel", "افتح youtube.com بحساب Google وأنشئ قناة"),
        ("Set the channel name and @handle from your brand kit", "ضع اسم القناة والمعرّف من ملف الهوية"),
        ("Verify the channel with your phone number (unlocks uploads over 15 min)",
         "فعّل القناة برقم هاتفك (يفتح رفع فيديوهات أطول من 15 دقيقة)"),
        ("Add the bio, description and keywords from your brand kit", "أضف النبذة والوصف والكلمات المفتاحية من ملف الهوية"),
        ("Publish the channel banner", "انشر غلاف القناة"),
        ("pin: copy the channel ID (UC...) from YouTube Studio settings into SOCIAL_PILOT_YOUTUBE_CHANNEL_ID",
         "pin: انسخ معرّف القناة (UC...) من إعدادات YouTube Studio إلى SOCIAL_PILOT_YOUTUBE_CHANNEL_ID"),
        ("Upload the profile picture in YouTube Studio > Customization > Profile",
         "ارفع صورة القناة في YouTube Studio ← التخصيص ← الملف الشخصي"),
    ],
    "tiktok": [
        ("Install TikTok and sign up with your Gmail address", "ثبّت تيك توك وسجّل بعنوان Gmail نفسه"),
        ("Switch to a Business or Creator account (free, in settings)", "حوّل إلى حساب أعمال أو منشئ (مجاني من الإعدادات)"),
        ("Set the username and display name from your brand kit", "ضع اسم المستخدم والاسم الظاهر من ملف الهوية"),
        ("Add the bio and link from your brand kit", "أضف النبذة والرابط من ملف الهوية"),
        ("pin: sign in to TikTok in your publishing Chrome profile and set SOCIAL_PILOT_TIKTOK_ACCOUNT to the exact "
         "name the account check reports", "pin: سجّل دخول تيك توك في متصفح النشر واضبط SOCIAL_PILOT_TIKTOK_ACCOUNT "
         "على الاسم نفسه الذي يعرضه فحص الحساب"),
    ],
    "instagram": [
        ("Install Instagram and sign up with your Gmail address", "ثبّت إنستغرام وسجّل بعنوان Gmail نفسه"),
        ("Switch to a professional account (settings → account type)", "حوّل إلى حساب احترافي (الإعدادات ← نوع الحساب)"),
        ("Set the username and name from your brand kit", "ضع اسم المستخدم والاسم من ملف الهوية"),
        ("Add the bio from your brand kit", "أضف النبذة من ملف الهوية"),
    ],
    "facebook": [
        ("Create a Facebook Page (not a profile) with your account", "أنشئ صفحة فيسبوك (وليس ملفاً شخصياً) بحسابك"),
        ("Set the page name and category from your brand kit", "ضع اسم الصفحة وتصنيفها من ملف الهوية"),
        ("Add the description and profile picture", "أضف الوصف وصورة الصفحة"),
        ("pin: copy the Page/Business asset ID into SOCIAL_PILOT_FACEBOOK_ASSET_ID",
         "pin: انسخ معرّف الصفحة/الأصل التجاري إلى SOCIAL_PILOT_FACEBOOK_ASSET_ID"),
    ],
    "mastodon": [
        ("Choose a Mastodon instance and create your account there",
         "اختر خادماً في Mastodon وأنشئ حسابك عليه"),
        ("Create an access token with read:accounts, write:media and write:statuses scopes",
         "أنشئ رمز وصول بصلاحيات read:accounts وwrite:media وwrite:statuses"),
        ("pin: set the HTTPS instance origin, access token and account ID in the SOCIAL_PILOT_MASTODON_* environment variables",
         "pin: اضبط عنوان الخادم HTTPS ورمز الوصول ومعرّف الحساب في متغيرات SOCIAL_PILOT_MASTODON_*"),
    ],
    "bluesky": [
        ("Create a Bluesky account and generate an app password in account settings",
         "أنشئ حساب Bluesky ورمز تطبيق من إعدادات الحساب"),
        ("Use your handle or email as the identifier; do not use your main account password",
         "استخدم المعرّف أو البريد، ولا تستخدم كلمة مرور الحساب الأساسية"),
        ("pin: set SOCIAL_PILOT_BLUESKY_IDENTIFIER, SOCIAL_PILOT_BLUESKY_APP_PASSWORD and your account DID",
         "pin: اضبط SOCIAL_PILOT_BLUESKY_IDENTIFIER وSOCIAL_PILOT_BLUESKY_APP_PASSWORD ومعرّف DID"),
    ],
}


def ensure_steps(q: Queue) -> None:
    """Insert any missing checklist rows; existing progress is kept."""
    with q.connect() as db:
        for platform, steps in STEPS.items():
            for index, (title_en, title_ar) in enumerate(steps, 1):
                db.execute(
                    "INSERT INTO setup_steps(platform,step_index,title_en,title_ar) VALUES(?,?,?,?) "
                    "ON CONFLICT(platform,step_index) DO UPDATE SET title_en=excluded.title_en, title_ar=excluded.title_ar "
                    "WHERE title_en<>excluded.title_en OR title_ar<>excluded.title_ar",
                    (platform, index, title_en, title_ar),
                )


def checklist(q: Queue) -> list[dict]:
    ensure_steps(q)
    with q.connect() as db:
        rows = db.execute("SELECT * FROM setup_steps ORDER BY platform, step_index").fetchall()
    return [dict(row) for row in rows]


def mark_done(q: Queue, platform: str, step_index: int) -> bool:
    return set_step(q, platform, step_index, True)


def set_step(q: Queue, platform: str, step_index: int, done: bool) -> bool:
    ensure_steps(q)
    with q.connect() as db:
        return bool(db.execute(
            "UPDATE setup_steps SET done=?, done_at=CASE WHEN ? THEN CURRENT_TIMESTAMP END "
            "WHERE platform=? AND step_index=? AND done<>?", (done, done, platform, step_index, done)).rowcount)


def reset_platform(q: Queue, platform: str) -> int:
    with q.connect() as db:
        return db.execute("UPDATE setup_steps SET done=0, done_at=NULL WHERE platform=?", (platform,)).rowcount


def summary(q: Queue) -> dict[str, str]:
    ensure_steps(q)
    with q.connect() as db:
        rows = db.execute(
            "SELECT platform, count(*) AS total, sum(done) AS done FROM setup_steps GROUP BY platform").fetchall()
    return {row["platform"]: f"{int(row['done'] or 0)}/{row['total']}" for row in rows}


def pins_ready(q: Queue) -> dict[str, bool]:
    """Platforms whose 'pin:' (configuration) step is done."""
    with q.connect() as db:
        rows = db.execute("SELECT platform, done FROM setup_steps WHERE title_en LIKE 'pin:%'").fetchall()
    return {row["platform"]: bool(row["done"]) for row in rows}
