# تهيئة المنصات

تجهّز Social Pilot حضور علامة على 28 منصة (انظر الكتالوج في النهاية) من
إعدادات واحدة، وتتابع تطوير كل بروفايل. لكنها **لا تنشئ الحسابات دون مراقبة** ولا تجمع كلمات مرور المنصات.

## لماذا لا يكفي Gmail وحده؟

تسجيل Gmail في Social Pilot يثبت ملكية صندوق البريد محليًا، لكنه لا يخوّل
إنشاء حسابات في منصات أخرى. أغلب المنصات تطلب صاحب الحساب عند نقاط الثقة
وتحظر التسجيل الآلي:

- كلمة مرور يدخلها المالك عبر مسار آمن،
- CAPTCHA أو فحوص روبوت،
- رموز تحقق بالبريد/SMS أو تحقق بالهاتف،
- إدخال تاريخ الميلاد على المنصة نفسها،
- الهوية والضرائب والدفع قبل صرف أرباح الربح.

لذلك تنفذ المنصة **أقصى أتمتة آمنة**: الإعدادات، توليد الهوية والبروفايلات
بالذكاء الاصطناعي أو بديل حتمي، مرشحو معرّفات وفق قواعد كل منصة، قائمة
تطوير لكل منصة، تقويم نشر متقاطع لمدة 30 يومًا، سجل حسابات موجودة يرفض
التكرار، آلة حالات قابلة للاستئناف مع مهلة إعادة محاولة، وسجل تدقيق دون
أسرار. يكمل المالك فقط نقاط التحقق أعلاه على صفحات المنصة الرسمية.

لا يوجد تجاوز CAPTCHA أو تفاعل وهمي أو تجربة كلمات مرور أو تسجيل آلي مخالف
لشروط المنصات. إذا حظرت منصة التسجيل مؤقتًا (مثل إعادة إرسال رمز TikTok أو
خطأ الخطوة الأخيرة في X)، سجّل الحالة `blocked` والرسالة الدقيقة، وأعد
المحاولة بعد المهلة بدل الضغط المتكرر على النموذج.

## الإعدادات والأمان

افتح **تهيئة المنصات** في اللوحة المحلية، أو استخدم REST API أو CLI.
تشمل الإعدادات Gmail المسجل، اسم العلامة، المجال، الجمهور، اللغات، الشخصية
الثابتة، المنطقة الزمنية، جدول النشر، هدف الربح، مزود/نموذج الذكاء
الاصطناعي، والمنصات المفعلة.

لا تُحفظ الأسرار في الإعدادات أو SQLite:

- تبقى مفاتيح الذكاء الاصطناعي في متغيرات البيئة؛ يُحفظ فقط اسم المتغير في
  `ai.secret_ref`.
- لا تقبل التهيئة كلمات مرور المنصات أو كلمات مرور التطبيقات.
- تُرفض تواريخ الميلاد ولا تُحفظ أبدًا؛ أدخلها فقط على صفحة تسجيل المنصة عند
  طلبها. تُمسح قيمة `birthdate` القديمة من إعدادات اللوحة تلقائيًا.

## سير العمل

1. احفظ إعدادات المشغّل.
2. ولّد البروفايلات وتقويم 30 يومًا. مع مزود ذكاء اصطناعي متوافق مع OpenAI
   يقترح النموذج الركائز والكلمات والنبذات والنصوص، ثم تُراجع وتُقص محليًا.
   دون مزود يعمل بديل حتمي دون شبكة. توفر المعرّف يبقى غير مؤكد حتى فحصه
   على المنصة.
3. لكل منصة، تحقق أولًا من وجود حساب لبريد Gmail. إن وجد، سجّله كحساب موجود
   وأعد استخدامه/حوّله؛ ترفض المنصة تسجيل معرّف ثانٍ مختلف بعده.
4. افتح رابط التسجيل الرسمي، أكمل نقاط المالك، ثم سجّل المعرّف/الرابط واعمل
   على قائمة التطوير: الصورة، الغلاف، النبذة/الرابط/التصنيف، اللوحات/قوائم
   التشغيل، منشور تعريف مثبت، روابط متبادلة، ومراجعة الربح. كل مهمة موسومة
   `api` أو `guided` أو `human`.
5. تابع الحالة لكل منصة، مع رفض الانتقالات غير القانونية ومهلة أسّية لإعادة
   محاولة المحظور/الفاشل.

## أوامر CLI

```bash
social-pilot provision settings
social-pilot provision set-settings settings.json
social-pilot provision generate
social-pilot provision list
social-pilot provision calendar
social-pilot provision mark-existing pinterest stoneandsignaldocs --url https://www.pinterest.com/stoneandsignaldocs/
social-pilot provision retry tiktok
```

## حدود الربح

التهيئة تجهّز البروفايلات؛ لا تضمن الترتيب أو المتابعين أو ساعات المشاهدة أو
قبول الربح أو الإيرادات. الأهلية والمراجعة والهوية والضرائب والدفع وتوفر
البرامج حسب الدولة تقررها كل منصة ويكملها المالك. حافظ على عناوين وصور
مصغرة صادقة، وافصح عن محتوى الذكاء الاصطناعي عند الطلب، واستخدم وسائط
أصلية أو مرخصة فقط.

## مشغّل التهيئة التلقائي (بمساعدة المتصفح)

يحاكي هذا ما حدث فعليًا عند إنشاء حسابات العلامة المرجعية: يفتح المشغّل
صفحة التسجيل الرسمية، ويملأ حقول العلامة غير السرية (الاسم، المعرّف
المرشح، النبذة، الرابط، Gmail المسجل)، ثم يتوقف بينما يدخل المالك كلمة
المرور / يحل CAPTCHA / يدخل رمز البريد أو SMS / يدخل تاريخ الميلاد / يكمل
تحقق الهاتف أو الهوية، ويمكنه جلب رمز البريد من Gmail المسجل، ثم يتحقق من
البروفايل وينتقل إلى إعداده. الإنشاء الكامل دون مراقبة تحظره المنصات
وشروطها؛ نقاط التحقق أعلاه هي اللحظات البشرية الوحيدة.

الخطوات لكل منصة: التحقق من حساب موجود ← فتح التسجيل الرسمي ← الملء
المسبق ← نقاط تحقق المالك ← التحقق من البروفايل ← إعداد البروفايل. تُحفظ
حالة التشغيل والخطوات في SQLite مع سجل تدقيق دون أسرار. إن وجد حساب أصلًا
تُتخطى خطوات الإنشاء ويُسجّل الحساب الموجود دون تكرار. وإن حظرت المنصة
التسجيل مؤقتًا يتوقف التشغيل ويسجّل الرسالة الدقيقة ويجدول إعادة محاولة
بمهلة أسّية.

### السائقون

- `manual` (الافتراضي): دون تحكم في المتصفح؛ تعرض اللوحة/CLI الرابط
  الرسمي والقيم الدقيقة للصق، وتؤكد كل نقطة تحقق.
- `extension`: يقود Chrome الخاص بك عبر جسر إضافة Social Publish الحالية.
  يفتح الصفحة الرسمية في تبويب ظاهر، ويملأ الحقول النصية غير السرية فقط
  (لا يلمس كلمة المرور/التاريخ/الرمز/الهاتف أبدًا)، ويكشف حالات الحساب
  الموجود وCAPTCHA والحظر المؤقت، ويترك التبويب مفتوحًا لك. إن لم تكن
  الإضافة متصلة يتوقف مع تعليمات الإعداد بدل إفشال الحساب.

### رموز تحقق Gmail

يبحث أمر `provision code <platform> --confirm` في بريد آخر يوم فقط ومن
نطاقات مرسل المنصة الرسمية فقط، ويتجاهل كل مرسل آخر، ويشترط أن تكون
الرسالة خلال 30 دقيقة، ويعرض الرمز مرة واحدة للإدخال الفوري. لا يُسجّل
الرمز ولا يُحفظ أبدًا. رموز Mastodon تعتمد على الخادم ويقرأها المشغّل في
Gmail بنفسه.

```bash
social-pilot provision run-start instagram --driver extension
social-pilot provision run-advance instagram --driver extension
social-pilot provision code instagram --confirm
social-pilot provision run-confirm instagram --handle stoneandsignaldocs
social-pilot provision run-status instagram
social-pilot provision run-retry x --force
```

## كتالوج المنصات (28 منصة)

كل منصة أدناه موصولة بالإعدادات وتوليد البروفايل وقائمة التطوير ومشغّل
المتصفح ولوحة التحكم وAPI وCLI. «الكيان» هو ما يُنشأ فعلًا (صفحة/قناة/
خادم/نشرة ليست حسابًا شخصيًا ثانيًا). الربح دائمًا مشروط بالأهلية والمراجعة
والبلد وهوية/ضرائب/دفع المالك — ولا يُوعد به أبدًا.

| المنصة | المجموعة | الكيان | التسجيل الرسمي | نقاط تحقق المالك | الربح |
|---|---|---|---|---|---|
| `youtube` YouTube | video | channel | https://www.youtube.com/create_channel | confirm, phone, identity | Partner Program thresholds + review, then owner AdSense identity/tax/payment. |
| `tiktok` TikTok | video | profile | https://www.tiktok.com/signup | dob, password, email_code, captcha | Creator Rewards only in eligible countries with follower/view thresholds. |
| `rumble` Rumble | video | channel | https://rumble.com/register.php | password, captcha, email_code, identity | Ad/licensing revenue after channel verification; identity, tax and payment setup by the owner; approval and rates are Rumble's decision. |
| `dailymotion` Dailymotion | video | channel | https://www.dailymotion.com/register | password, captcha, email_code | Partner monetization is eligibility/review based; owner completes identity, tax and payment details. |
| `vimeo` Vimeo | video | channel | https://vimeo.com/join | password, email_code | No general ad share; money comes from paid plans, rentals/OTT or client work. A paid plan purchase is always the owner's decision. |
| `twitch` Twitch | live | channel | https://www.twitch.tv/signup | dob, password, captcha, email_code, phone | Affiliate/Partner programs have follower/viewer/stream thresholds, then owner identity, tax and payment setup. |
| `kick` Kick | live | channel | https://kick.com/signup | password, captcha, email_code | Partner/affiliate revenue is eligibility based and paid only after owner identity, tax and payment setup. |
| `facebook` Facebook Page | social | page | https://www.facebook.com/pages/create | confirm, identity | Content Monetization is invite/eligibility based; owner identity/tax/payment. |
| `instagram` Instagram | social | profile | https://www.instagram.com/accounts/emailsignup/ | password, captcha, email_code | Gifts/subscriptions/badges are follower and country eligibility based. |
| `threads` Threads | social | profile | https://www.threads.com/ | confirm | No open direct payout program; funnel/community value. |
| `pinterest` Pinterest | social | business_profile | https://www.pinterest.com/business/create/ | dob, password | No general ad share; affiliate/brand traffic value. |
| `x` X | social | profile | https://x.com/i/flow/signup | password, captcha, phone | Ad revenue sharing needs Premium, verified followers and impression thresholds. |
| `snapchat` Snapchat | social | public_profile | https://accounts.snapchat.com/accounts/signup | dob, password, captcha, phone, sms_code | Spotlight/Public Profile monetization is eligibility/invite based with owner identity, tax and payment setup. |
| `tumblr` Tumblr | social | blog | https://www.tumblr.com/register | dob, password, captcha, email_code | Tips/Post+ style features are eligibility and country dependent; treat Tumblr mainly as discovery/community. |
| `mastodon` Mastodon | social | profile | https://joinmastodon.org/servers | confirm, password, email_code | No platform payout; donations/funnel value. |
| `bluesky` Bluesky | social | profile | https://bsky.app/ | password, email_code | No platform payout; funnel/community value. |
| `reddit` Reddit | community | profile | https://www.reddit.com/register/ | password, captcha, email_code | Contributor Program needs eligibility (country, karma, awards) and owner identity/payment setup; most communities forbid self-promo spam. |
| `telegram` Telegram Channel | community | channel | https://telegram.org/ | phone, sms_code, confirm | Channel ad revenue sharing needs a large subscriber base and an eligible country, paid via Telegram's system; not guaranteed. |
| `discord` Discord Server | community | server | https://discord.com/register | dob, password, captcha, email_code, confirm | Server Subscriptions need eligibility, an eligible country and owner identity/payment setup; most servers earn nothing directly. |
| `medium` Medium | publishing | publication | https://medium.com/m/signin | confirm, email_code | Partner Program needs an eligible country, membership rules and owner tax/payment setup; earnings depend on member reading time. |
| `substack` Substack | publishing | publication | https://substack.com/signup | email_code, confirm | Paid subscriptions via Stripe (eligible country, owner identity/tax/bank); Substack takes a revenue share. |
| `soundcloud` SoundCloud | audio | profile | https://soundcloud.com/signup | password, captcha, email_code | Premier monetization is eligibility based (original audio, rights, owner payment setup); upload only audio you own or licensed. |
| `spotify_podcasters` Spotify for Podcasters | audio | podcast_show | https://podcasters.spotify.com/ | confirm, email_code | Ads/subscriptions for shows are eligibility and country dependent; owner completes identity, tax and payment setup. |
| `patreon` Patreon | monetization | creator_page | https://www.patreon.com/signup | password, email_code | Memberships minus Patreon/payment fees; payout needs owner identity, tax forms and bank/payment details. |
| `kofi` Ko-fi | monetization | creator_page | https://ko-fi.com/account/register | password, email_code | Tips/memberships/shop via the owner's Stripe or PayPal; fees and country availability apply. |
| `linkedin` LinkedIn Page | business | page | https://www.linkedin.com/company/setup/new/ | confirm, captcha | No general creator ad share; value is leads, newsletter reach and sponsored work. Page ads are paid by the owner, never auto-bought. |
| `linktree` Linktree | business | link_page | https://linktr.ee/register | password, captcha, email_code | Commerce/affiliate features are eligibility based; mainly a hub linking every other profile. |
| `google_business` Google Business Profile | business | business_profile | https://business.google.com/create | confirm, phone, identity | No direct payout; value is local search/Maps discovery for a real business or service area. |

جلب رمز Gmail يعمل فقط حيث ترسل المنصة رموزًا بالبريد من نطاقات رسمية؛ رموز Telegram (هاتف/تطبيق) وMastodon (الخادم) يقرأها المالك. روابط دعوة Discord وعرض Spotify وخرائط Google Business تُسجل يدويًا لأنها تحمل معرّفات منصات لا أسماء مستخدمين.

تحسينات لوحة التحكم: بحث/تصفية بالنص والمجموعة والحالة؛ ملخص حالة مع أوقات إعادة المحاولة القادمة؛ بدء جماعي لتشغيلات كل المنصات المفعلة (كل تشغيل يتوقف عند نقاط تحققه)؛ تصدير/استيراد JSON لحالة التهيئة بلا أسرار. CLI: ‏`provision platforms [--check]` و`provision summary` و`provision export` و`provision import <file>` و`provision bulk-start`. API: ‏`GET /api/v1/provisioning/export` و`POST /api/v1/provisioning/import` و`POST /api/v1/provisioning/bulk-start`.

## خزنة المالك المشفرة (الهاتف، العنوان، كلمات المرور، بيانات البطاقة)

عيّن `SOCIAL_PILOT_VAULT_PASSPHRASE` (12 حرفًا على الأقل) في البيئة؛ لا تُحفظ
ولا تُسجل ولا تُصدّر أبدًا. ملف الخزنة — الهاتف (E.164)، العنوان الكامل، اختيار
كلمة المرور، وبيانات الدفع — مشفر عند الحفظ بـAES-256-GCM (المفتاح عبر
PBKDF2-HMAC-SHA256 بـ600 ألف تكرار)؛ تحفظ SQLite النص المشفر فقط، والتصدير/
الاستيراد لا يشملان بيانات الخزنة أبدًا.

اختيار كلمة المرور: `generate` يولّد كلمة مرور قوية فريدة لكل منصة (طول 12-64
وسياسة رموز من اختيارك؛ إعادة التوليد تبطل القديمة)، أو `user` يحفظ كلمة مرورك
مشفرة فقط. الملء التلقائي (سائق الإضافة) يملأ كلمة المرور/الهاتف/العنوان **على
نطاق التسجيل الرسمي للمنصة فقط وبعد تأكيد صريح** لكل ملء؛ القيم مؤقتة ولا
تُسجل أبدًا. السائق اليدوي يستخدم النسخ بعد التأكيد مع إخفاء تلقائي. تبقى
CAPTCHA ورموز SMS والهوية نقاط تحقق بشرية. الإظهار/الملء محدود المعدل؛ تعرض
اللوحة حالة مقنعة فقط؛ القفل يمسح المفتاح من الذاكرة؛ عبارة المرور الخاطئة
تفشل مغلقة.

**البطاقة البنكية:** رقم البطاقة الكامل (PAN) وCVV **لا يُحفظان ولا يُملآن
أبدًا في أي مكان** (PCI/الأمان). تحفظ الخزنة العلامة وآخر 4 أرقام وشهر/سنة
الانتهاء واسم الحامل فقط لتعرف أي بطاقة تستخدم. يُرفض إدخال يشبه PAN/CVV في
اللوحة وAPI وCLI والاستيراد. عند نقطة الدفع تكتب البطاقة الكاملة مباشرة في
صفحة المنصة/مزود الدفع.

## الأتمتة بنقرة واحدة (من Gmail والإعدادات)

كل شيء يعمل مما تدخله مرة واحدة: بريد Gmail المسجل، العلامة/المجال/الجمهور/
اللغات/الشخصية/المنطقة الزمنية/الجدول، مزود الذكاء الاصطناعي (يبقى المفتاح
في متغير بيئة؛ تحفظ الإعدادات اسمه فقط)، الخزنة المشفرة (الهاتف/العنوان/
سياسة كلمة المرور)، وهدف جاهز: `video` أو `community` أو `monetization` أو
`all` (28 منصة). يتحقق معالج البدء من كل ذلك في إدخال واحد ويعرض قائمة
جاهزية (هوية Gmail، وصول Gmail IMAP، وجود متغير مفتاح الذكاء الاصطناعي، فتح
الخزنة، اتصال إضافة Chrome) دون كشف أي قيمة سرية.

**سير العمل بنقرة واحدة بالضبط**

1. اللوحة ← التهيئة: احفظ إعدادات المشغل مرة، واحفظ/افتح الخزنة مرة، ثم في
   **الأتمتة بنقرة واحدة** اختر الهدف والسائق واضغط *بنقرة واحدة: طبّق الهدف
   وشغّل الكل* — أو استخدم API/CLI المعالج أدناه بحمولة JSON واحدة.
2. تُولّد البروفايلات وتقويم 30 يومًا إن غابت. ثم تُقاد المنصات المفعلة
   **بالتسلسل**: فحص حساب موجود (لا تكرار أبدًا)، فتح التسجيل الرسمي، ملء
   حقول العلامة غير السرية، والتقدم التلقائي عبر كل خطوة غير بشرية.
3. يتوقف التشغيل فقط عند نقاط المالك: CAPTCHA، رمز SMS/الهاتف، تاريخ
   الميلاد، الهوية/الضرائب/الدفع، وكلمة المرور/رمز البريد عند إيقاف
   الأتمتتين أدناه. تأكيد نقطة التحقق (قائمة اللوحة أو API أو CLI) يستأنف
   تلك المنصة تلقائيًا ويكمل الباقي.
4. المنصة المحظورة مؤقتًا لا توقف الأخريات أبدًا: تُتخطى، تحتفظ بعائقها
   الدقيق، ويعيدها `retry-due` بعد مهلة متزايدة حتى
   `automation.max_retry_attempts`، ولا يعمل أبدًا في ساعات الهدوء
   (`automation.quiet_start`–`automation.quiet_end` بمنطقتك الزمنية).
5. يعرض التقدم النسبة الإجمالية للجاهزية، حالة كل منصة، قائمة نقاط التحقق
   التالية (الإجراءات السريعة أولًا)، الإجراءات البشرية المتبقية تقديريًا،
   وسجل إشعارات الأتمتة.

**أتمتتان اختياريتان (متوقفتان افتراضيًا)**

- `automation.gmail_code_opt_in`: عند تفعيله صراحة، تُجلب رموز تحقق البريد
  تلقائيًا **فقط** من نطاقات مرسل المنصة الرسمية، من بريد حديث فقط، وتُملأ
  مؤقتًا على النطاق الرسمي بسائق الإضافة، ولا تُحفظ ولا تُسجل أبدًا. عند
  إيقافه يبقى سير الرمز بالتأكيد أولًا كما هو. يمكن أيضًا تصنيف إشعارات
  Gmail الحديثة من المرسلين الرسميين (ترحيب/تحقق/حظر/أمان) دون إرجاع نصوص
  أو رموز.
- `automation.autofill_owner_fields` (أو تأكيد لكل تشغيل): ملء كلمة مرور/
  هاتف/عنوان الخزنة تلقائيًا على نطاقات التسجيل الرسمية أثناء التشغيل
  بنقرة واحدة. بدونه تبقى كلمة المرور والهاتف نقطتي تحقق يدويتين.

إعداد البروفايل عبر API الرسمي (Mastodon/Bluesky/بيانات YouTube) يعمل فقط
خلف بوابات البث الحالية وببيانات مثبتة ويُتحقق منه بالقراءة قبل تعليم أي
مهمة API منجزة؛ مهام التطوير الموجهة لا تُكمل تلقائيًا دون تحقق أبدًا.
الأمان كما هو: لا حل أو تجاوز CAPTCHA، لا حسابات وهمية/مكررة، لا أسرار
نصية، لا رقم بطاقة كامل/CVV، توقف عند الحظر المؤقت.

CLI: ‏`provision wizard <file>` ‏(JSON ‏`{settings, preset, vault, start,
confirm_autofill}`)، و`provision automation-plan`، و`provision
automation-start [--confirm-autofill]`، و`provision automation-status`،
و`provision automation-resume <platform> [--handle H --url U --existing]`،
و`provision automation-retry-due`.

API: ‏`GET /api/v1/automation/plan`، و`GET /api/v1/automation/status`،
و`POST /api/v1/automation/wizard`، و`POST /api/v1/automation/start`،
و`POST /api/v1/automation/resume`، و`POST /api/v1/automation/retry-due`.
