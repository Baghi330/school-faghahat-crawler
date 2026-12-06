# School Faghahat Crawler (JSON Export Only)

این نسخه فقط برای Crawl و ذخیره خروجی محلی است. در آن هیچ کد یا وابستگی Elasticsearch و هیچ سرویس Embedding وجود ندارد.

## خروجی

برای هر کتاب یک پوشه ساخته می‌شود:

```text
output/
  books/
    1000000/
      book.json
      manifest.json
      volume_001.jsonl
      volume_002.jsonl
```

- `book.json`: مشخصات کتاب و فهرست مطالب استخراج‌شده.
- `manifest.json`: وضعیت آخرین اجرا، جلدها، فایل‌های خروجی و خطاها.
- `volume_NNN.jsonl`: هر خط یک Chunk مستقل به همراه شناسه، شناسه کتاب، جلد، صفحه، ترتیب صفحه و ترتیب Chunk است.
- `data/crawler.sqlite3`: رجیستری کتاب‌ها و وضعیت صفحات برای ادامه Crawl پس از توقف.

شناسه داخلی کتاب از `1000000` شروع می‌شود و در SQLite پایدار می‌ماند. شناسه Chunk نیز بر اساس شناسه کتاب، جلد، ترتیب صفحه و ترتیب Chunk ساخته می‌شود.

## نصب

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```
##  آخرین ایدی 
```bash
ایدی بعدی آخرین کتاب 
1000330
```

## آخرین موضوعات 
```bash
 "تاریخ و جغرافیا" 
 "سیره" 
 "اخلاق"
```

## اجرا

ابتدا کتاب‌های قابل کشف را شناسایی کن:

```bash
python -m app.main discover
python -m app.main list-books
```

ابتدا فقط یک کتاب را آزمایشی Crawl کن:

```bash
python -m app.main crawl --source-book-id 26395
```

فقط یک جلد:

```bash
python -m app.main crawl --source-book-id 26395 --volume 1
```

ادامه Crawl کتابی که قبلاً شروع شده:

```bash
python -m app.main resume --source-book-id 26395
```

پس از بررسی خروجی چند کتاب، برای Crawl دسته‌ای در `.env` مقدار زیر را فعال کن:

```env
CRAWL_ALL_ENABLED=true
```

سپس:

```bash
python -m app.main crawl-all
# یا محدود به 10 کتاب
python -m app.main crawl-all --limit 10
```

برای Crawl بر اساس دسته‌بندی موضوعی (با تفکیک کامل کتاب‌ها):

```bash
# بر اساس آدرس صفحه دسته‌بندی
python -m app.main crawl-category --category "https://lib.eshia.ir/سیاسی/all"

# یا بر اساس نام دسته‌بندی
python -m app.main crawl-category --category "سیاسی"
python -m app.main crawl-category --category "علوم عقلی"
python -m app.main crawl-category --category "تاریخ و جغرافیا" "سیره" "اخلاق"

# یا محدود کردن به تعداد مشخصی از کتاب‌های آن دسته
python -m app.main crawl-category --category "سیاسی" --limit 5
```

## کراول کتابخانه قائمیه

پکیج `ghaemiyeh` همین ساختار خروجی فقاهت را برای سایت `ghaemiyeh.com` تولید می‌کند:

```bash
python -m ghaemiyeh.main list-categories
python -m ghaemiyeh.main discover --limit 20

# شناسه عددی کتاب (book_id) هنگام اجرا پرسیده می‌شود
python -m ghaemiyeh.main crawl --source-book-id 700538
python -m ghaemiyeh.main resume --source-book-id 700538

# برای کراول دسته‌ای، شناسه شروع هم پرسیده می‌شود
python -m ghaemiyeh.main crawl-all --limit 10

# دیدن زیرموضوع‌های یک دسته
python -m ghaemiyeh.main list-categories --category-id 48951

# کراول بر اساس موضوع و ساب‌موضوع (با اسم یا ID)
python -m ghaemiyeh.main crawl-category --category "اخلاق و تربیت اسلامی" --sub-category "اخلاق خانواده و اجتماع" --limit 20
python -m ghaemiyeh.main crawl-category --category "کتب فارسی" --sub-category "اخلاق و تربیت اسلامی" --limit 20
python -m ghaemiyeh.main crawl-category --category 48951 --sub-category 52475 --limit 20
```

اگر اسم موضوع در سطح اول پیدا نشود، ابتدا داخل «کتب فارسی» جست‌وجو می‌شود. برای کتاب‌های عربی، دسته‌ی والد را صریح بدهید: `--category "الکتب العربیة"`.

کراول یک ساب‌موضوع، کتاب‌های زیرموضوع‌های آن را هم شامل می‌شود. مثلاً `52475` (اخلاق و تربیت اسلامی) کتاب‌های `52479` (اخلاق خانواده و اجتماع) را هم برمی‌گرداند.

خروجی در `output/ghaemiyeh/books/<book_id>/` با فایل‌های `volume_000.jsonl`, `book.json`, `book_v0.json` و `manifest.json` ذخیره می‌شود. شناسه هر سند به شکل `۴حرف از نام کتاب + _ + ۸ کاراکتر تصادفی` است؛ مثلاً `bhar_hkiderut`.

برای سریع‌تر شدن کراول، مقدار `GHAEMIYEH_REQUEST_DELAY` در `.env` قابل تنظیم است (پیش‌فرض `0.2` ثانیه).

## نکات مهم

1. این نسخه فقط فایل JSON/JSONL تولید می‌کند؛ نه به Elasticsearch وصل می‌شود و نه Embedding می‌سازد.
2. برای جلوگیری از درخواست‌های پیاپی، بین درخواست‌ها تأخیر وجود دارد و `robots.txt` رعایت می‌شود.
3. ساختار HTML سایت ممکن است بین کتاب‌ها متفاوت باشد. پیش از اجرای سراسری، خروجی چند کتاب و چند جلد را بررسی کن و در صورت نیاز Selectorها را در `.env` تنظیم کن.
4. اگر صفحه‌ای خطا بدهد، وضعیت آن در SQLite ثبت می‌شود و اجرای بعدی آن را دوباره امتحان می‌کند.
5. فایل‌های JSONL به‌صورت append نوشته می‌شوند؛ صفحه‌ای که با موفقیت ثبت شده در اجرای بعدی تکرار نمی‌شود. اگر خروجی یک کتاب را دستی پاک کردی، وضعیت همان صفحات را نیز از SQLite پاک کن یا فایل SQLite را پس از پشتیبان‌گیری اصلاح کن.
6. کشف خودکار کتاب‌ها به لینک‌هایی بستگی دارد که از صفحه شروع در دسترس‌اند؛ کامل بودن فهرست کتاب‌ها و صحت استخراج تمام صفحات تا زمان اعتبارسنجی روی HTML واقعی تضمین‌شده نیست.

## قالب هر خط JSONL

هر خط یک سند Chunk است و برای مرحله بعدی Import/Embedding قابل استفاده خواهد بود. فیلدهای اصلی شامل `id`, `book_id`, `book_title`, `volume_number`, `page_number`, `page_order`, `page_id`, `page_chunk_count`, `sub_order`, `child_order`, `content`, `lang`, `meta_info` و `footnotes` هستند.


کتب فارسی تا ایدی 1012290 عکس ندارند