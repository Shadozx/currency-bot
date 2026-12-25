from datetime import datetime, timezone

from currency_bot.parser import parse_channel_html, parse_rate_text

SAMPLE_WITH_EMOJIS = """м. Львiв, вул. Стефаника 15
8:00 - 20:00, без вихiдних. 

🇺🇸USD 44,9 - 45,2
🇪🇺EUR 48,3 - 48,6
🇵🇱PLN 10,82 - 10,9
🇬🇧GBP 57 - 57,8
🇨🇭CHF 52,1 - 52,8
🇨🇦CAD 30,7 - 31,4

EUR/USD 1,073
USD/EUR 1,078

Актуальний курс уточнюйте у менеджера

Тариф на суму понад 10 000 USDT:
Наш $ - ваш USDT: 1,3% з нас
Наш USDT - ваш $: 1,8% з вас

Наш $ гарний - ваш USDT: 1,1% з нас
Наш USDT - ваш $ гарний: 1,6% з вас
"""

SAMPLE_WITHOUT_EMOJIS = """м. Львiв, вул. Стефаника 15
8:00 - 20:00, без вихiдних. 

USD 44,9 - 45,2
EUR 48,3 - 48,6
PLN 10,82 - 10,9
GBP 57 - 57,8
CHF 52,1 - 52,8
CAD 30,7 - 31,4

EUR/USD 1,073
USD/EUR 1,078

Наш $ - ваш USDT: 1,3% з нас
Наш USDT - ваш $: 1,8% з вас
Наш $ гарний - ваш USDT: 1,2% з нас
Наш USDT - ваш $ гарний: 1,7% з вас
"""

SAMPLE_PROMO = """⚡️ ПРОДАЄМО ЕМІСІЮ ⚡️

🔷 Номінал: 1$🇺🇸USD — 70 грн
🔷 Номінал: 2$🇺🇸USD — 70 грн
"""


def test_parse_rate_text_with_emojis():
    ts = datetime(2026, 12, 24, 10, 2, 14, tzinfo=timezone.utc)
    post = parse_rate_text(SAMPLE_WITH_EMOJIS, post_id=72742, posted_at=ts)

    assert post is not None
    assert post.numeric_post_id == 72742
    assert set(post.rates.keys()) == {"USD", "EUR", "PLN", "GBP", "CHF", "CAD"}
    assert post.rates["USD"].buy == 44.9
    assert post.rates["USD"].sell == 45.2
    assert post.rates["PLN"].buy == 10.82
    assert post.rates["PLN"].sell == 10.9
    assert post.rates["GBP"].buy == 57.0
    assert post.cross_rates["EUR/USD"].value == 1.073
    assert post.cross_rates["USD/EUR"].value == 1.078
    assert len(post.usdt_tariffs) == 4
    assert any("Стефаника 15" in o.location for o in post.offers)


def test_parse_rate_text_without_emojis():
    ts = datetime(2026, 12, 24, 11, 0, 0, tzinfo=timezone.utc)
    post = parse_rate_text(SAMPLE_WITHOUT_EMOJIS, post_id=72750, posted_at=ts)

    assert post is not None
    assert post.rates["USD"].buy == 44.9
    assert post.rates["USD"].sell == 45.2
    assert post.rates["CAD"].sell == 31.4
    assert len(post.usdt_tariffs) == 4
    assert post.usdt_tariffs[2].rate_text == "1,2% з нас"


def test_parse_promo_is_ignored():
    ts = datetime(2026, 12, 24, 9, 30, 0, tzinfo=timezone.utc)
    assert parse_rate_text(SAMPLE_PROMO, post_id=72737, posted_at=ts) is None


def test_parse_channel_html():
    html = """
    <div class="tgme_widget_message" data-post="obmen24Lviv/72737">
      <div class="tgme_widget_message_text">⚡️ ПРОДАЄМО ЕМІСІЮ ⚡️<br/>1$ USD — 70 грн</div>
      <time datetime="2026-12-24T09:30:47+00:00"></time>
    </div>
    <div class="tgme_widget_message" data-post="obmen24Lviv/72742">
      <div class="tgme_widget_message_text">🇺🇸USD 44,9 - 45,2<br/>🇪🇺EUR 48,3 - 48,6<br/>🇵🇱PLN 10,82 - 10,9</div>
      <time datetime="2026-12-24T10:02:14+00:00"></time>
    </div>
    """
    posts = parse_channel_html(html, "obmen24Lviv")
    assert len(posts) == 1
    assert posts[0].numeric_post_id == 72742
    assert posts[0].rates["USD"].sell == 45.2
    assert posts[0].rates["EUR"].buy == 48.3
