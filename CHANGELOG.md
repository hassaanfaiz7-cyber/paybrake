# Changelog

## 0.2.0 (2026-12-13)

### Added
- **Page evidence.** `guard_checkout(..., page=page)`, `guard_checkout_async`, and `paybrake.collect_evidence(page)`
  send what the agent's own browser shows, as an optional `page_evidence` field on `/check`. It's validated strictly
  and used only for the same registrable domain; otherwise it's ignored with a reason. One JS collector is shared
  by the SDK and the server render.
- **other_offers.** Prices the agent saw at other stores, as `other_offers=[{url, price, currency}]`. With 2 or more,
  a price under half their median is flagged ("Price is far below the other stores you looked at").
- **Merchant signals.** Prepay-only or crypto/gift-card-only payment; EU and German shops with no Impressum, or no
  register/VAT ID; a company with only free-mail or mobile contacts.
- **Site age from Certificate Transparency** (SSLMate, `SSLMATE_API_KEY`) when RDAP has no date. RDAP stops at the
  registrable domain (bundled Public Suffix List).
- **Render fallback** when a store refuses the cheap fetch. Parallel stage 1, a domain-level cache, and an early
  return once the score reaches block.

### Changed
- `young_domain` weight 20 → 30.
- A new TLS certificate only counts on a new site.
- LLM judge: a flag counts only if a second, independent call agrees.

### Fixed (fail closed)
- Page evidence that is a bot wall or block page (access denied, captcha, press and hold, DataDome / PerimeterX /
  Akamai text, geo block, 403), or that has under 80 visible words and no price, is no longer treated as verified.
- A failed RDAP lookup with no clear CT age (none, or a 30–89-day lower bound) now marks the check incomplete
  (step_up) instead of letting it pass as verified.

## 0.1.0 (2026-11-27)
- First package: client-only base install, `[server]` extra, `paybrake serve` / `paybrake setup`, explicit
  judge-disabled mode.
