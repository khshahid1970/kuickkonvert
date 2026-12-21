"""Release 10.5 (30 Nov 2026): Google signals added to the Privacy Notice (adviser-approved
text) and the consent version bumped so Consent-Controlled visitors are asked again."""
import html as _h
import re

import pytest

import app as kk
import config


@pytest.fixture(scope="module")
def client():
    was = kk.limiter.enabled
    kk.limiter.enabled = False
    yield kk.app.test_client()
    kk.limiter.enabled = was

PARA = ("Google signals: We use Google signals in our Google Analytics property. Google signals can link visit "
        "data from our site with information from the Google Accounts of signed-in users who have turned on ads "
        "personalisation, giving us aggregated reports on age range, gender, interests and cross-device usage; "
        "these reports do not identify individual visitors to us. In the Consent-Controlled Locations, Google "
        "signals operates only if you accept both Analytics and Advertising, and you can change your choice at any "
        "time via Cookie settings in our footer. Outside those locations, it operates when our Google tags load as "
        "described in section 9, subject to the opt-out choices described there. Google signals features do not "
        "accumulate data for visits where advertising storage is denied, including when you reject Advertising or "
        "your browser sends a Global Privacy Control (GPC) signal (see section 13). You can review and manage "
        "activity associated with your Google Account through Google My Activity and manage Ads Personalization "
        "through Google My Ad Center.")
ROW = ("Google Signals data Google signed-in data is subject to Google’s applicable retention rules and our "
       "Google Analytics retention setting of 14 months. Demographic and interest data, including age, gender and "
       "interests, is subject to Google’s separate two-month retention limit, regardless of our property "
       "retention setting.")


def _text(client, path):
    raw = client.get(path).get_data(as_text=True)
    raw = re.sub(r"<script.*?</script>|<style.*?</style>", " ", raw, flags=re.S)
    raw = re.sub(r"</?(a|strong|em)\b[^>]*>", "", raw)  # inline tags: no extra space
    return re.sub(r"\s+", " ", _h.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def test_google_signals_paragraph_exact_and_in_section_7(client):
    t = _text(client, "/privacy")
    assert PARA in t
    assert t.index("7. Google Analytics") < t.index(PARA) < t.index("8. Google Ads")


def test_google_signals_links(client):
    raw = client.get("/privacy").get_data(as_text=True)
    assert '<a href="https://myactivity.google.com/" target="_blank" rel="noopener">Google My Activity</a>' in raw
    assert '<a href="https://myadcenter.google.com/" target="_blank" rel="noopener">Google My Ad Center</a>' in raw


def test_retention_row_exact_and_in_section_16(client):
    t = _text(client, "/privacy")
    assert ROW in t
    assert t.index("16. How long we keep personal data") < t.index(ROW) < t.index("17. Your data-protection rights")
    assert "follows the same 14-month setting" not in t


def test_consent_version_bumped_and_served(client):
    assert config.CONSENT_VERSION == "2026-11-30.1"
    raw = client.get("/", headers={"CF-IPCountry": "DE"}).get_data(as_text=True)
    assert '"version": "2026-11-30.1"' in raw


def test_release10_dates_unchanged_elsewhere():
    # Only the Privacy Notice date moves; Release 10 dates shown elsewhere stay 26 Nov 2026.
    assert config.R10_DATE_TEXT == "26 November 2026"
    assert config.RELEASE10_DATE == "2026-11-26"
    # Release 11.1 (21 Dec 2026): the notice changed again (section 10, LaunchNest badge removed).
    assert config.STATIC_LASTMOD["privacy"] == config.R11_1_PRIVACY_DATE
