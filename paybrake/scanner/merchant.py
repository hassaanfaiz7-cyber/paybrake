"""Merchant-legitimacy signals v1 (Part M step 3): tells real scam shops show that the page checks missed.

* Payment methods: what the shop says it accepts, from page text, link texts and logo labels (img alt, svg
  title, aria-label). Signal: prepayment / bank transfer only, with no card or buyer-protected method; stronger:
  crypto-only or gift-card-only.
* Company details (EU domains or German-language shops): an Impressum / imprint link, and a company register
  or VAT ID in it (or in the page footer).
* Contact quality: a shop presenting as a company (GmbH, Ltd, Inc...) whose only e-mail is free-mail, or whose
  only phone number is a mobile one. Weak.

Everything here only reads text; nothing found means "unknown", never a signal on its own.
"""
import re
from urllib.parse import urljoin, urlparse

# --- Payment methods -----------------------------------------------------------------------------
PAYMENT_PATTERNS = {
    "bank_transfer": r"vorkasse|(bank)?[üu]berweisung|ueberweisung|bank ?transfer|wire transfer|sepa[- ]transfer|"
                     r"pay(ment)? in advance|prepayment|virement bancaire|bonifico( bancario)?|bankoverschrijving|"
                     r"przelew|transferencia bancaria|direct bank deposit",
    "card": r"visa|master ?card|maestro|american express|amex|credit ?cards?|debit ?cards?|kreditkarten?|"
            r"carte bancaire|cartes? de cr[ée]dit|tarjeta|karta płatnicza|card payments?|diners club|discover card|"
            r"(pay(ment)?|paying) (by|with) (credit |debit )?card",
    "paypal": r"pay ?pal",
    "klarna": r"klarna|sofort(überweisung)?|afterpay|clearpay|affirm|riverty|kauf auf rechnung|rechnungskauf|"
              r"pay later|später bezahlen",
    "wallet": r"apple ?pay|google ?pay|shop ?pay|amazon ?pay|samsung pay",
    "cod": r"cash on delivery|\bcod\b|nachnahme|contrareembolso|paiement à la livraison|pobranie",
    "crypto": r"bitcoin|\bbtc\b|crypto ?currenc(y|ies)|pay (with|in) crypto|\busdt\b|tether|ethereum|\beth\b|litecoin",
    "gift_card": r"pay(ment)? (with|by|using|via) (an? )?((steam|google play|itunes|apple|amazon) (gift ?)?cards?|"
                 r"gift ?cards?)|paysafe ?card|"
                 r"steam (gift )?cards? as payment|gift ?cards? as (a )?payment",
}
_PAYMENT = {name: re.compile(r"(?<![\w])(?:" + pat + r")(?![\w])", re.I) for name, pat in PAYMENT_PATTERNS.items()}
PROTECTED = {"card", "paypal", "klarna", "wallet", "cod"}  # buyer-protected or pay-after-delivery


def payment_methods(text: str) -> list[str]:
    return [name for name, rx in _PAYMENT.items() if rx.search(text or "")]


def payment_signals(methods: list[str]) -> tuple[bool, bool]:
    """(prepay_only, crypto_or_gift_card_only). Unknown (no methods mentioned) is neither."""
    found = set(methods)
    prepay_only = "bank_transfer" in found and not (found & PROTECTED)
    exotic_only = bool(found) and found <= {"crypto", "gift_card"}
    return prepay_only, exotic_only


# --- EU shops: imprint and company ID --------------------------------------------------------------
EU_TLDS = {"de", "at", "ch", "fr", "it", "es", "nl", "be", "lu", "pl", "cz", "sk", "hu", "pt", "ie", "dk", "se",
           "fi", "gr", "ro", "bg", "hr", "si", "ee", "lv", "lt", "cy", "mt", "eu"}
GERMAN_WORDS = re.compile(r"\b(und|der|die|das|nicht|mit|für|warenkorb|versand|kostenlos|lieferung|bestellen|"
                          r"jetzt|zahlung|preis|inkl|zzgl|mwst|kaufen|artikel)\b", re.I)
IMPRINT_LINK = re.compile(r"impressum|imprint|legal[ -]notice|mentions[ -]l[ée]gales|colofon|aviso[ -]legal|"
                          r"note[ -]legali|nota[ -]legale|stopka redakcyjna|company[ -]info|anbieterkennzeichnung",
                          re.I)
# A company register entry or a VAT ID: HRB 12345, Amtsgericht ..., FN 123456a, USt-IdNr DE123456789, ...
COMPANY_ID = re.compile(
    r"\b(HR[AB]\s?\d{2,6}|handelsregister|registergericht|amtsgericht|firmenbuch(nummer)?|FN\s?\d{3,6}\s?[a-z]\b|"
    r"companies house|company (registration )?(number|no\.?)\s*:?\s*\d{6,8}|registered in england|"
    r"kvk(-nummer)?\s*:?\s*\d{8}|siren|siret|rcs [a-z]+|regon|krs\s*:?\s*\d{10}|nip\s*:?\s*\d{3}|"
    r"ust\.?-?\s?id(nr|\.|-nr)?|umsatzsteuer-?identifikations|uid(-nr)?\s*:?\s*ATU\d{8}|vat (id|no|number|reg)|"
    r"(DE|ATU|FR[0-9A-Z]{2}|IT|ES[0-9A-Z]|NL|BE0?|PL|CZ|DK|SE|FI|PT|IE|LU|CHE-?)\s?\d[\d. ]{7,13}\d)\b", re.I)


IMPRINT_LAW_TLDS = {"de", "at", "ch"}  # an Impressum is a legal requirement there (and on German-language shops)


def is_german(text: str) -> bool:
    words = (text or "").split()
    return len(words) >= 40 and len(GERMAN_WORDS.findall(text)) / len(words) >= 0.03


def is_eu_shop(host: str, text: str) -> bool:
    tld = (host or "").rsplit(".", 1)[-1].lower()
    return tld in EU_TLDS or is_german(text)


def imprint_required(host: str, text: str) -> bool:
    """Part M (your rule): a missing Impressum counts only where it's a legal requirement: German-language shops
    and .de / .at / .ch domains."""
    return (host or "").rsplit(".", 1)[-1].lower() in IMPRINT_LAW_TLDS or is_german(text)


def imprint_link(links: list[tuple[str, str]], base: str) -> str | None:
    """URL of the first link that looks like an imprint, on the same host."""
    host = urlparse(base).hostname
    for text, href in links:
        if IMPRINT_LINK.search(text or "") or IMPRINT_LINK.search(urlparse(href or "").path):
            url = urljoin(base, href)
            if urlparse(url).hostname == host and url.startswith(("http://", "https://")):
                return url
    return None


def has_company_id(text: str) -> bool:
    return bool(COMPANY_ID.search(text or ""))


# --- Contact quality --------------------------------------------------------------------------------
COMPANY_FORM = re.compile(r"\b(GmbH|UG \(haftungsbeschränkt\)|UG|AG|KG|OHG|e\.K\.|Ltd\.?|Limited|LLC|L\.L\.C\.|"
                          r"Inc\.?|Corp\.?|S\.?A\.?R\.?L\.?|SAS|S\.L\.|S\.r\.l\.|B\.V\.|Sp\. z o\.o\.|s\.r\.o\.|"
                          r"Pty Ltd|PLC)(?![\w])")
EMAIL = re.compile(r"\b[\w.+-]+@([\w-]+(\.[\w-]+)+)\b")
FREEMAIL = {"gmail.com", "googlemail.com", "outlook.com", "outlook.de", "hotmail.com", "hotmail.de", "live.com",
            "live.de", "yahoo.com", "yahoo.de", "ymail.com", "aol.com", "aol.de", "gmx.de", "gmx.net", "gmx.at",
            "gmx.com", "web.de", "icloud.com", "me.com", "proton.me", "protonmail.com", "mail.com", "mail.ru",
            "yandex.ru", "yandex.com", "qq.com", "163.com", "126.com", "zoho.com", "t-online.de", "freenet.de"}
# Phone numbers: DE/AT/UK only (mobile prefixes are clear there). Pakistani stores use mobiles routinely.
PHONE_INTL = re.compile(r"(?:\+|00)\s?(?:49|43|44)[\s\d/().-]{6,18}\d")
# Local-format numbers (0151 ..., 0650 ..., 07xxx ...) are read only on DE/AT/UK shops: elsewhere a 0-prefixed number
# isn't a DE/AT/UK number, and its prefix says nothing about mobile vs landline (Part M holdout: diners.com.pk).
PHONE_LOCAL = re.compile(r"\b0\d[\d\s/().-]{6,16}\d")
LOCAL_PHONE_TLDS = {"de", "at", "uk"}
MOBILE_INTL = re.compile(r"^(?:(?:\+|00)490?1[5-7]|(?:\+|00)430?6[5-9]|(?:\+|00)440?7)")
MOBILE_LOCAL = {"de": re.compile(r"^01[5-7]"), "at": re.compile(r"^06[5-9]"), "uk": re.compile(r"^07")}


def contact_quality(text: str, host: str) -> tuple[bool, bool]:
    """(company with only free-mail addresses, company with only mobile numbers).

    Phone numbers: +49/+43/+44 anywhere; local 0-prefixed numbers only on .de/.at/.uk or German-language shops."""
    if not COMPANY_FORM.search(text or ""):
        return False, False
    domains = {m.group(1).lower() for m in EMAIL.finditer(text)}
    domains = {d for d in domains if not d.endswith((".png", ".jpg", ".webp", ".svg", ".gif"))}
    freemail_only = bool(domains) and domains <= FREEMAIL
    tld = (host or "").rsplit(".", 1)[-1].lower()
    countries = [tld] if tld in LOCAL_PHONE_TLDS else (["de", "at"] if is_german(text) else [])
    clean = lambda m: re.sub(r"[\s/().-]", "", m.group(0))
    ok_len = lambda p: 9 <= len(re.sub(r"\D", "", p)) <= 15
    intl = [p for p in map(clean, PHONE_INTL.finditer(text)) if ok_len(p)]
    local = [p for p in map(clean, PHONE_LOCAL.finditer(text)) if ok_len(p)] if countries else []
    is_mobile = lambda p: (bool(MOBILE_INTL.match(p)) if p.startswith(("+", "00"))
                           else any(MOBILE_LOCAL[c].match(p) for c in countries))
    phones = intl + local
    mobile_only = bool(phones) and all(is_mobile(p) for p in phones)
    return freemail_only, mobile_only


def merchant_features(text: str, links: list[tuple[str, str]], labels: list[str], host: str,
                      imprint_text: str | None, imprint_url: str | None, imprint_fetched: bool) -> dict:
    """Merchant features from the page (and the imprint page, if one was read).

    imprint_text: the imprint page's text when it was read; imprint_fetched False = there's an imprint link
    but its page couldn't be read (company ID unknown, no signal)."""
    link_text = " ".join(t for t, _ in links)
    pay_text = " ".join([text, link_text, " ".join(labels)])
    methods = payment_methods(pay_text)
    prepay_only, exotic_only = payment_signals(methods)
    eu = is_eu_shop(host, text)
    company_text = " ".join([text, imprint_text or ""])
    out = {"payment_methods": methods, "payment_prepay_only": prepay_only, "payment_exotic_only": exotic_only,
           "eu_shop": eu, "imprint_required": eu and imprint_required(host, text), "imprint_found": None,
           "company_id_found": None}
    if eu:
        out["imprint_found"] = imprint_url is not None or bool(re.search(r"\bimpressum\b", text or "", re.I))
        if has_company_id(company_text):
            out["company_id_found"] = True
        elif out["imprint_found"] and (imprint_text is not None or imprint_url is None):
            out["company_id_found"] = False  # imprint read (or inline on the page) and no register or VAT ID
        # else: imprint link exists but couldn't be read -> unknown
    freemail, mobile = contact_quality(company_text, host)
    out["company_freemail_only"], out["company_mobile_only"] = freemail, mobile
    return out
