# Windbell · 风铃

[简体中文](README.md) · **English**　[Install](#install) · [Privacy](#privacy) · [Fix a broken page](#fix-a-broken-page) · [Development](#development)

Windbell is a Chrome privacy extension with a macOS menu bar app. It blocks known advertising and tracking requests in Chrome. Optional AI classification helps it recognize site-specific analytics, session replay and diagnostic traffic as you browse.

**Built-in rules work immediately. Cloud learning is off by default.** With learning enabled, Windbell classifies redacted samples after a request succeeds. It applies the decision to future requests automatically. Pages never wait for a model response.

![Windbell’s Mac dashboard shows an hour of blocked requests. The Chrome popup shows the last two minutes on the current page and offers pause controls.](docs/images/overview.png)

*The interface is in Simplified Chinese. The screenshots use fictional sites and synthetic data from an isolated test environment.*

## Install

You need **macOS 13+, Google Chrome 145+, Python 3.10+** and a Swift toolchain. Windbell has been tested on Apple Silicon. The first build requires Xcode Command Line Tools and an internet connection.

1. Run these commands in Terminal. The installer builds the Mac app, creates an isolated Python environment and registers a Chrome native messaging host for your user account.

   ```bash
   git clone https://github.com/IceSeaOnly/Windbell.git
   cd Windbell
   bash ./安装.command
   ```

2. Go to `chrome://extensions`, enable **Developer mode** and click **Load unpacked**. Choose the folder revealed in Finder. You can also press `⌘⇧G` in the file picker and paste this path.

   ```text
   ~/Library/Application Support/TraceQuiet/app/extension
   ```

3. Pin Windbell and open its popup on an ordinary web page. **本地服务已连接** means the extension can reach the local service. The 16 built-in rules are already active.

Close the window to keep Windbell in the menu bar. Select **打开风铃** to reopen it. Even after you quit the Mac app, Chrome continues to enforce rules and starts the local service on demand.

### Enable AI learning (optional)

1. Set `OPENAI_API_KEY` in your local login environment. Windbell reuses an existing key. This check prints only the detection result.

   ```bash
   /bin/zsh -lc 'if [[ -n "$OPENAI_API_KEY" ]]; then echo OK; else echo MISSING; fi'
   ```

2. Open **模型设置** (Model settings) and click **用合成样本验证连接** (Test with synthetic data). Once the test succeeds, enable **自主学习与异常诊断** (Learning and diagnosis). The test, classification and diagnosis use your OpenAI API account and may incur charges.
3. Optionally enable **向模型提供脱敏接口上下文** (Share redacted endpoint context). Review the additional fields under [Privacy](#privacy).

<details>
<summary>See the model settings and 15-day cache</summary>

<p align="center"><img src="docs/images/settings.png" width="610" alt="Learning is on, extra endpoint context is off, and new decisions are valid for 15 days."></p>

</details>

## How Windbell decides

A note editor might send frequent `204 No Content` responses for both autosaves and pointer tracking. Frequency and response size help Windbell select candidates. The model evaluates their purpose. In the example below, Windbell blocks `/telemetry/ui` and lets `/auto/save` through.

<p align="center"><img src="docs/images/learning.png" width="720" alt="Learning history shows blocked analytics, allowed saves, a large response skipped and an uncertain request left under observation."></p>

1. **Chrome checks rules first.** Manifest V3 `declarativeNetRequest` enforces both built-in and learned rules. An unfamiliar request can reach its destination before Windbell learns about it.
2. **The extension groups observations.** It combines successful requests by top-level site, destination origin, path, method and resource type. A `204` or a known response size of at most 128 bytes counts as small. Responses observed to exceed 4 KiB are excluded from classification. A short response alone does not establish tracking.
3. **The local host asks for a classification.** When enabled, the Python host sends up to 12 candidates per batch to `gpt-6-luna` through the OpenAI Decisions API. Local code maps the returned categories to exact-path blocks, allowed requests or further observation. [Classifier](host/model.py) · [Rule generation](extension/features.js)
4. **Decisions are reused.** Blocks, allows, observations and large-response exclusions are cached for **15 days** by default. New decisions can last 1–365 days. An expired block stays active until the next match triggers a new assessment and it succeeds. Other expired entries are sampled again after the next successful response.

A rule covers all query strings and request body variants within its scope. This can affect unrelated operations that share an endpoint. Dynamic paths, encrypted payloads and WebSocket messages also limit classification.

## Privacy

| Mode | On your device | Sent to OpenAI |
| --- | --- | --- |
| Default | Enforce rules and record candidate features and block events | No automatic model calls. The manual connection test sends a built-in synthetic sample |
| Learning enabled | Group samples and cache decisions | Sample IDs, same-host flags, methods, resource types, size categories, counts, field categories from a fixed vocabulary and statistics for the same recipient |
| Extra context enabled | Filter host labels, path segments and field names | Also includes the destination host, redacted path templates, field names and masked structures of small JSON responses |
| Report a broken page | Count recent matches, visible controls, loading indicators and error messages | When diagnosis is enabled and there are candidates, send rule IDs, rule sources, hit counts, ages, vocabulary-limited hints and page structure counts |

The extension extracts field names from query strings and supported request bodies in the browser. For accessible, small Fetch and XHR JSON responses, it replaces every scalar with `"*"` and keeps at most the first element’s structure in each array. A masked response might look like this.

```json
{"saved": "*", "items": [{"id": "*", "title": "*"}]}
```

Model inputs exclude cookies, authorization headers, query values, raw request and response bodies, page text and screenshots. **Hostnames, paths and field names may still reveal business context.** Enable additional context only when appropriate. [Redaction code](host/store.py) · [Decisions API](https://developers.openai.com/api/docs/guides/decisions)

- The extension requests access to HTTP and HTTPS sites to observe requests, extract response structures and apply rules. It counts page elements only during diagnosis. Incognito mode is disabled. [Permission list](extension/manifest.json)
- Chrome starts the Python host on demand via Native Messaging. Chrome stores rules, exceptions and queued batches. SQLite stores site names, endpoint paths, block events and decision receipts locally.
- Local data lives in `~/Library/Application Support/TraceQuiet`. The database retains up to 6,000 endpoint patterns, 2,000 aggregated events, 300 decision calls and about eight days of trend data. Use fictional domains and synthetic samples in issue reports. Keep history databases, HAR files and keys private.

## Fix a broken page

<p align="center"><img src="docs/images/popup-dark.png" width="336" alt="The dark popup lets you report a broken page, pause on this page or pause for the whole site."></p>

| What you need | What to click |
| --- | --- |
| Diagnose a failure | Select **此页面不正常** (Report a broken page) and retry the action. With diagnosis enabled, Windbell tests up to three candidate rules one at a time in the current tab. If a request gets through and loading or error indicators decrease, it saves a site exception. You can also confirm with **页面已恢复** |
| Pause temporarily | **在此页面暂停** (Pause on this page) survives a reload of the same URL. Navigating to another URL or closing the tab ends the pause |
| Pause for a site | **在此网站暂停** (Pause on this site) covers the current host and its subdomains. Click again to resume |
| Find a specific request | Open **桌面记录** (Desktop records) → **最近拦截** (Recent blocks). Filter the latest 100 aggregated records by site, page or endpoint |

Pausing controls blocking. To stop observation, disable Windbell in Chrome. During diagnosis, the site or the user retries the original action. Windbell never replays writes on your behalf.

<details>
<summary>See recent blocks and matching rule IDs</summary>

<p align="center"><img src="docs/images/recent.png" width="720" alt="The recent blocks list shows sites, page paths, destinations, match counts and rule IDs."></p>

</details>

## Development

| Directory | Contents |
| --- | --- |
| [extension/](extension/) | Chrome extension, 16 preset rules, redacted sampling, popup and recovery |
| [host/](host/) | Python native messaging host, SQLite, model calls and retry queue |
| [desktop/](desktop/) | SwiftUI and AppKit menu bar app, dashboard and build script |
| [tests/](tests/) | Offline unit tests and isolated browser integration test |

The offline tests use the Python standard library. To rebuild just the desktop app, run `bash desktop/build.sh`.

```bash
python3 -m unittest discover -s tests -v
```

<details>
<summary>Run the Chrome for Testing integration test with live model calls</summary>

Install Chrome for Testing 145+ and substitute its executable path below. The test uses a temporary browser profile, an isolated SQLite database and a loopback HTTP server. Synthetic traffic exercises tracking prevention, autosave, pause and resume, diagnosis and offline blocking.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt websocket-client
.venv/bin/python tests/browser_smoke.py --browser "/path/to/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"
```

</details>

### Updates, troubleshooting and removal

- **Update** — Run `git pull --ff-only` and `bash ./安装.command` in the checkout, then reload Windbell at `chrome://extensions`. Quit the running Mac app from the menu bar and reopen it.
- **本地服务未就绪 (Local service unavailable)** — Check the loaded extension directory and `~/Library/Application Support/Google/Chrome/NativeMessagingHosts/local.tracequiet.host.json`. The manifest’s `key` is the public key that keeps the extension ID stable. The installer uses it to register the allowed extension origin. [Chrome documentation](https://developer.chrome.com/docs/extensions/reference/manifest/key)
- **云端学习暂缓 (Cloud learning delayed)** — See **模型决策** (Model decisions) for the failure and retry status. Existing rules remain active while the service recovers.
- **Uninstall** — Remove the extension in Chrome, quit the menu bar app and remove the native host registration file above. To erase local history and settings, also delete `~/Library/Application Support/TraceQuiet`.

## License

The code is available under the [MIT License](LICENSE). Interface icons are from [Phosphor Icons](extension/art/Phosphor-LICENSE.txt). The [wind chime artwork](desktop/Brand/chime-master.png) was created with OpenAI’s image generation tools. [Icons.swift](desktop/Brand/Icons.swift) builds the icon sizes.
