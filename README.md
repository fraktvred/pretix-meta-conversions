# pretix-meta-conversions

A [pretix](https://pretix.eu) plugin that reports ticket-shop purchases to Meta (Facebook)
through the **[Conversions API](https://developers.facebook.com/docs/marketing-api/conversions-api/)**
— server-to-server, from your pretix installation, instead of from the visitor's browser.
Settings are **per event**, and nothing is ever sent for a visitor who did not grant
**marketing cookie consent**.

This is the server-side counterpart to `pretix-meta-pixel`. It can be used instead of the
pixel, or alongside it (see [Deduplication](#deduplication-with-the-meta-pixel)).

## Why server-side

The browser pixel loses conversions to ad blockers, tracking prevention (Safari ITP,
Firefox ETP) and users who simply close the tab before the confirmation page renders. The
Conversions API sends the purchase from your server, so:

- **Ad blockers cannot suppress it.** The conversion is reported by pretix, not the browser.
- **No order secret leaks.** The browser pixel fires on the confirmation page, whose URL
  contains the order's access secret, and offers no hook to scrub it. This plugin never
  sends that URL — it reports the checkout URL instead.
- **No third-party code in your shop.** The only script this plugin injects is a small
  same-origin file that reads the consent choice and fills in two hidden form fields. It
  makes no requests of its own and sets no cookie. The visitor's browser never contacts
  Meta, and no `Content-Security-Policy` changes are needed.
- **It reports the real conversion.** By default the purchase is sent when the order is
  actually *paid*, not merely placed — which the browser cannot observe at all, because
  payment often completes days later or entirely off-site.

## How it works

Consent lives in the browser, the conversion happens on the server, and the two are days
apart. The plugin bridges that gap in three steps:

1. **Consent travels in the checkout form.** pretix keeps cookie consent in the browser's
   `localStorage`, which the server cannot read. Instead of mirroring that state into a
   cookie or the session, the plugin renders two hidden fields into the checkout form
   (`checkout_confirm_page_content`, which pretix renders *inside* the form) and
   `consent.js` fills them from `window.pretix.cookie_consent`. The answer therefore
   arrives with the very request that creates the order — the single moment it is needed.
   No extra request, no cookie, no session write, and withdrawal is honoured because the
   fields are refreshed as the form is submitted.
2. **Capture at checkout.** When an order is created (`order_meta_from_request`) — the one
   moment where the order and the visitor's browser exist together — the plugin stores
   exactly four facts on the order, plus a consent marker. **If the consent field does not
   say yes, nothing is captured.**
3. **Delivery.** When the order is paid (or placed), a Celery task builds the event and
   POSTs it to Meta. It runs after the database transaction commits, retries transient
   failures with backoff, and gives up immediately on permanent ones such as an invalid
   token. Every attempt is recorded in the order's log.
4. **Forgetting.** As soon as the conversion has been reported — or reporting has become
   impossible — the four identifiers are deleted from the order again.

### Why those four, and only those four

Each exists *only* inside the visitor's HTTP request and cannot be reconstructed later,
while the conversion is reported later still:

| Captured | Why it cannot be obtained at send time |
|---|---|
| `ip` | Meta **requires** `client_ip_address` for `action_source: website`; also a primary matching signal |
| `ua` | Meta requires `client_user_agent` alongside it |
| `fbp` | Meta's browser-ID cookie, readable only from that request |
| `fbc` | the ad click ID — the link between a click and this order, and the strongest attribution signal there is |

Deliberately **not** captured: the event timestamp (that is the order's own `datetime`) and
the shop URL (identical for every order of an event, so it is derived at send time). Both
end up in the payload Meta receives; neither is worth storing on an order.

The only state that has to survive between pages is the ad click ID, because it arrives on
the landing page and is needed at checkout. It is kept in a single `sessionStorage` entry,
written only after consent was granted and cleared when consent is withdrawn. Values that
reach the server as form input (the click ID, the consent flag) are validated against
Meta's identifier format before they are stored or forwarded.

Because everything Meta needs is captured up front, the purchase is still attributable
when the payment confirmation arrives days later from a bank, with no browser in sight.

## Events emitted

| Meta event | When | Carries |
|---|---|---|
| `Purchase` | order paid (default) or order placed | value, currency, order code, hashed buyer identifiers, browser context |

Funnel events such as `PageView`, `ViewContent` and `AddToCart` are deliberately not sent:
server-side they would carry no more information than the browser pixel already provides,
while sending Meta a record of every page a visitor opened. Use `pretix-meta-pixel` if you
want those.

## Deduplication with the Meta Pixel

If you run both this plugin and a browser pixel, Meta must be told that the two `Purchase`
events are the same conversion, or it will count it twice. Meta collapses events that share
the same `event_name` **and** `event_id`. This plugin uses a deterministic, documented ID:

```
<event slug>.<order code>.purchase        e.g.  testevent.ABC12.purchase
```

Any browser-side integration that passes the identical string as `eventID` will be
deduplicated against it:

```js
fbq('track', 'Purchase', {value: 42.0, currency: 'EUR'}, {eventID: 'testevent.ABC12.purchase'});
```

`pretix-meta-pixel` does not currently send an `eventID`, so running both **as shipped**
will double-count purchases. Either disable that plugin's `Purchase` toggle (recommended —
it is also the toggle that leaks the order secret), or teach it to emit the ID above.

## What is sent to Meta

Per purchase, and nothing else:

| Field | Hashed | Sent by default | Source |
|---|---|---|---|
| Email address | SHA-256 | yes | order contact email |
| Phone, first/last name, city, ZIP, state, country, customer ID | SHA-256 | **no** | order & invoice address |
| Product IDs, quantities, prices | no | **no** | order positions |
| Order value, currency, order code | no | yes | order |
| Event time, shop URL | no | yes | derived — order timestamp and event slug, never stored |
| IP address, user agent | no | yes | captured at checkout, deleted after reporting |
| `_fbp`, `_fbc` / click ID | no | yes | browser cookies / `fbclid`, deleted after reporting |

Hashing is done exactly as Meta specifies (trim, lowercase, strip punctuation, digits-only
phone numbers) — a mis-normalised value produces a valid-looking hash that silently never
matches. The rules are pinned down in `tests/test_capi.py`.

Orders created in the backend or over the API are **never** reported: they carry no browser
context and, more importantly, no consent record, so there would be no lawful basis for
sending them. The same single gate also makes reporting idempotent — once the identifiers
have been forgotten, a repeated trigger finds nothing to send. Test-mode orders are only
sent while a test event code is configured.

## Settings

Enable the plugin for an event, then open **Settings → Meta Conversions API**.

| Setting | Default | Notes |
|---|---|---|
| Dataset ID | — | Numeric dataset (pixel) ID from Events Manager |
| Access token | — | Events Manager → Settings → Conversions API. Stored in the pretix database; treat as a password |
| Report a purchase when the order is | `paid` | Free orders count as paid immediately |
| Send hashed email address | on | The strongest matching signal |
| Send hashed phone, name and address | off | Better match quality, considerably more personal data |
| Send product details | off | Value and currency alone suffice for campaign measurement |
| Test event code | — | Routes events to Events Manager → Test Events |
| Graph API version | `v25.0` | Meta retires versions on a rolling schedule |

Enable **cookie consent** for the event as well. The plugin fails closed: with no consent
banner there is no way to obtain consent, so it would never send anything — the settings
page warns you if that is the case.

## Data protection (Germany / GDPR)

This is operator guidance, not legal advice. Server-side tracking is **not** a way around
consent — if anything it demands more care, because the visitor's browser gives them no
sign that it is happening:

- **Consent is mandatory (Art. 6 GDPR).** §25 TDDDG covers reading and writing on the
  visitor's device; transmitting the IP address and hashed contact details to Meta for
  advertising needs an Art. 6(1)(a) legal basis regardless. Legitimate interest is not
  available. The plugin enforces opt-in and fails closed, but you must still provide a
  lawful consent banner.
- **Hashing is not anonymisation.** SHA-256 of an email address is pseudonymous data and
  remains personal data — Meta matches those hashes against its own user base, which is
  the entire purpose. Do not describe it as anonymous in your privacy policy.
- **Joint controllership (Art. 26 GDPR, CJEU *Fashion ID* C-40/17).** You and Meta are
  joint controllers for this processing. Accept Meta's controller addendum and make the
  essence of the arrangement available to data subjects.
- **Transfer to the USA.** Data goes to Meta in the US under the EU-US Data Privacy
  Framework (Meta is certified). Disclose this transfer.
- **Privacy policy & records.** Name the Conversions API, the categories of data sent (see
  the table above), the purposes, the recipient, the US transfer and the withdrawal path;
  maintain your Art. 30 records; assess whether a **DPIA (Art. 35)** is required — for ad
  conversion tracking it often is.
- **Data minimisation.** The extended matching and product-detail toggles are off by
  default on purpose. Turn them on only if you can justify the additional data. Only the
  four fields listed above are ever captured; anything derivable from what pretix already
  stores is derived rather than kept.
- **No cookie of its own.** The plugin sets no cookie, so there is nothing extra to list
  in your cookie policy. It uses one `sessionStorage` entry for the ad click ID, written
  only after consent.
- **Storage limitation (Art. 5(1)(e)).** The captured identifiers are deleted from the
  order as soon as the conversion has been reported, and equally on a permanent failure,
  since it will never be retried. In the common case they exist for **seconds**. When the
  purchase is reported on payment and payment is pending, they survive until it arrives —
  and a scheduled sweep removes them after **7 days** regardless, because Meta rejects
  events older than that, so the data is by then provably useless. This requires pretix's
  periodic task cronjob to be running.
- **Proof of consent.** What remains on the order afterwards is a single `consent: true`
  marker — not personal data — so each reported conversion still carries its own evidence
  that consent was given, for Art. 7(1) accountability.
- **Erasure on demand.** The plugin also registers a **data shredder** ("Meta Conversions
  API tracking data") to export and remove anything still in flight, like any other
  personal data in pretix.
- **Access token.** It is stored in the pretix database in plain text and grants write
  access to your dataset. Restrict who has event settings permissions.

## Installation

```bash
pip install -e .
```

Then, for an event:

1. Enable the **Meta Conversions API** plugin in the event's plugin settings.
2. Open **Settings → Meta Conversions API**, enter the dataset ID and access token, and save.
3. Enable **cookie consent** for the event (general settings), or nothing will ever be sent.
4. Verify with a **test event code** and Meta Events Manager → Test Events, then clear it.

A Celery worker must be running — delivery is asynchronous so a slow or failing Meta
response never blocks checkout.

## Debugging

The plugin fails closed at several points, and a conversion that is never reported looks
exactly like one that was never meant to be. Every one of those decisions is logged with a
reason, at `DEBUG` level, under the `pretix_meta_conversions` logger — turn it up wherever
your installation configures Django logging:

```python
LOGGING['loggers']['pretix_meta_conversions'] = {
    'handlers': ['console'],   # whatever handlers your installation uses
    'level': 'DEBUG',
    'propagate': False,
}
```

The lines are split across two processes, which is worth knowing before you go looking in
the wrong log:

| Log line | Process |
|---|---|
| consent fields rendered into the checkout form | web |
| what was captured on the new order, and why nothing was | web |
| order placed/paid, event queued or not and why | web |
| every reason the delivery task decided not to send | Celery worker |
| the outgoing event summary, the request, and Meta's verbatim answer | Celery worker |
| identifiers forgotten, and the periodic sweep | Celery worker |

Not everything waits for `DEBUG`. Anything that means a conversion is being lost for a
reason an operator has to act on is logged at `ERROR`, whether or not debug logging is on:

| `ERROR` | |
|---|---|
| The consent field arrived holding something other than `1` or empty | the consent bridge is broken; every conversion is being dropped |
| Consent was granted but the request yielded no client IP or user agent | usually a proxy that does not pass the client address on; the order can never be reported |
| The plugin is enabled but its dataset ID or access token is missing | nothing can be sent for this event |
| The shop URL could not be built | logged with the traceback; the event is still sent, without `event_source_url` |
| Meta rejected the event | its verbatim complaint, e.g. an invalid token |
| Meta answered `200` with an error body | counted as delivered everywhere else, so this is the only line that mentions it |
| Delivery gave up after the last retry | the conversion is lost for good |

Transient failures that will be retried are `WARNING`, with the attempt count. Successful
deliveries are `INFO`, with the `event_id`, `events_received` and `fbtrace_id`, so they can
be reconciled against Meta Events Manager without turning `DEBUG` on. Everything else —
every routine decision not to send — is `DEBUG`. Malformed Meta identifiers stay at `DEBUG`
too: they are unvalidated browser input, and a crafted request must not be able to fill the
log. All of it deliberately logs *which* identifiers were present, never their values —
the IP address, user agent and hashed contact details stay out of the log file. Meta's response body is logged in full; it carries no personal data and is the only
place that says why an event was rejected.

For the browser half — did consent actually reach the hidden fields? — append
`?meta_conversions_debug=1` to any shop URL. `consent.js` then narrates itself in the
browser console, and remembers the flag for the rest of the tab, so the interesting part
(the confirmation step, several pages later) is covered too. `?meta_conversions_debug=0`
turns it off again.

```
[meta-conversions] loaded, config: {consent_identifier: "meta_conversions"}
[meta-conversions] remembered click ID from fbclid: fb.1.1771500000000.AbC…
[meta-conversions] consent for meta_conversions is granted | fields on this page: yes | fbc: fb.1.…
[meta-conversions] checkout form submitted, refreshing the hidden fields
```

Two things in the browser do not wait for that flag either, because they mean the consent
bridge is broken for every visitor: a config element that cannot be parsed, and a checkout
form that carries one hidden field but not the other. Both go to `console.error`.

Beyond the logs, each order's own log in the pretix backend records the `sent` and
`failed` events, and a **test event code** routes deliveries to Events Manager → Test
Events, where Meta shows you what it actually received.

## Development

```bash
pip install -e .
python -m pytest
```

Tests use pretix's test settings (`tests/settings.py`) and cover the normalisation rules,
the consent gate, delivery and error handling, the shredder, and end-to-end rendering
through real pretix request handling. The plugin targets `pretix>=2024.1.0` and is tested
against 2026.7.0.

## License

Apache Software License.
