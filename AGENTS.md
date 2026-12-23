# AGENTS.md

Project knowledge here, never agent memory. [README](README.md): install/use. [Development](docs/DEVELOPMENT.md): build/CLI. This file: rationale, constraints, evidence.

## Standing rule for every agent: nothing about the owner's scans (owner, 2026-12-23)

- Applies to all that is committed or published: code, comments, tests, test names, docs, this file, commit messages, branches, PRs, issues, comments, release notes. Pass it to every subagent.
- Never push scans (`samples/`, git-ignored). Never write what a scan is (its kind, sender, language, looks), what it shows, any of its text, or a sample folder's name. No exception for old, harmless or useful details.
- Allowed: “various types of scans”, counts, measurements, geometry, scanner model. Test content made up, or public text (UDHR); never copied or adapted from a scan.
- Before each commit or post: read the whole diff and message for this. `tests/test_samples.py` (`PrivacyTest`) catches sample names and checked phrases, not descriptions.

## Goal and owner rules

- Replace ScanSnap Home for iX500 over Wi-Fi. `~/Downloads` PDF at least as good as its Document profile: cropped, deskewed, upright, blank sides dropped, B&W text, searchable.
- Research before building. Reuse existing software. No custom image processing (handwritten OpenCV crop/flatten/levels rejected), single-sheet tuning, or LLMs. Derive treatment from each page using established algorithms, objective scores (Tesseract), or limits with a physical/published basis.
- A change to how pages are processed needs a real scan in `samples/` that exercises it (owner, 2026-12-23).
- Code changes through `/principal:code`; direct only for simple changes the owner authorizes.
- Firmware updates in ScanSnap Home only. Failed/wrong update can leave scanner unusable; no safe test (owner, 2026-11-22). `firmware.NEWEST` from PFU's firmware page, per model.
- Change scanner settings (network, allowed Wi-Fi computers) only after showing the change and receiving explicit user action in the app.
- MIT project code, fresh history. Exclude upstream GPL-2.0 commits (Bram Heerink, Axel Lodyga) and GPL code; retained only uncopyrightable protocol facts. SANE and changes to its `fujitsu.c` stay GPL; linking exception permits MIT callers. Avoid AGPL Ghostscript; OCRmyPDF rasterizes with `pypdfium2`. Bundle every license and link SANE fork source. Keep LGPL-3.0 img2pdf replaceable as plain `.py`.

## Layout

- `sane-backends/`: [SANE clone](https://gitlab.com/sane-project/backends), `vens` branch, changes unpublished/uncommitted. `backend/fujitsu-vens.{c,h}` packets; end of `backend/fujitsu-scsi.h` Wi-Fi commands; `backend/fujitsu.c` `vens_*` hooks; `doc/sane-fujitsu.man`, `doc/descriptions/fujitsu.desc`. Config `wifi HOST` + `option wifi-hostid` + `option wifi-password`; device `fujitsu:wifi:HOST`. `VENS` packet magic/internal name only. Build into `sane-prefix/` per Development.
- `openscansnap/`:
  - Scan: `sane.py` config/`scanimage`; `saneapi.py` ctypes/libsane sensors, class owns init/exit; `monitor.py` scanner owner + PDF thread; `job.py` batch scan/PDF.
  - Discover/setup: `discovery.py` UDP search/Mac HostID; `scanner.py` setup, address following, password, `CONFIGURING` lock.
  - Images: `sheet.py` crop/deskew; `showthrough.py`; `shading.py` shaded boxes; `pictures.py` pictures among text; `pages.py` per-side decisions; `languages.py` Automatic OCR language; `pdf.py` img2pdf/OCRmyPDF; `ocrboxes.py` OCRmyPDF plugin for shaded boxes; `leptonica.py` stateless ctypes skew/halftone mask, load once via `functools.cache`.
  - Settings: `options.py` scan options; `config.py` + `defaults.toml`; `files.py` whole-file replacement/private directories.
  - Review: `review.py` latest scan/remake; `reviewwindow.py` window.
  - App: `menubar.py`, `wifiwindow.py` USB Wi-Fi setup, `firmware.py` newest per model, `appicon.py`, `updates.py` Sparkle, `bundle.py`, `selftest.py`; CLI `__main__.py`.
- `packaging/macos/languages.txt`: bundled languages besides English. Pinned `tessdata_fast` commit, SHA-256 per file checked at build. Bundle common document languages; avoid English-only menu (owner, 2026-11-22).
- `tests/`: `monitor.Device` fakes; `test_<module>.py` per module, `test_cli.py` CLI. Window tests inherit `offscreen.Offscreen` (keeps Python out of the Dock in every worker), alpha 0, never activate; no event loop, visible windows show spinning cursor (2026-11-23). Teardown fails if visible; menu tests mock review window. `test_wifi.py` drives `fake_ix500.py` on localhost with real `scanimage`; strict READ order; also answers search. Run with pytest-xdist (`uv run pytest`): 720 s in one process → 81 s, 12 workers (2026-12-23). `conftest.py` puts every module importing `fake_ix500` on one worker: iX500 ports fixed in backend; ≈78 s of that chain is the floor. `test_samples.py` makes one test per sheet; one test over all samples took 329 s alone. Six scan modes per sheet: whole suite 278 s, 10 workers, on a busy Mac; a sheet's test keeps what Tesseract read, not images (3.9 GB per worker, killed) (2026-12-23). PDF text there read in the sheet's own languages, not the stack's. Wait for the page thread before checking what it did (`pages_made`): races show under load. Test tools pinned in `requirements-test.txt`, apart from `requirements-dev.txt`, which the app build installs.
- Development scanner: iX500, firmware 0U00 (latest at verification), Silex Wi-Fi. SANE config `~/.config/open-scansnap/sane.d/`.

## Wi-Fi scan protocol

Verified 2026-11-22 unless dated otherwise. UDP 52217 registration/search; TCP 53219 reservation; TCP 53218 commands; TCP 55265 advertised host trigger (PFU: “Scan button notice”). Quit ScanSnap Home helpers (`SshResident`, etc.) or scanner reports busy.

### Reservation

128 bytes on 53219, big-endian. ScanSnap Home `+[SsSvcPCWIFITelReserveScanner initCreateSendData:…]`.

| Offset | Field |
|---|---|
| 0 | Length (128) |
| 4 | `"VENS"` |
| 8 | Command 0x11 |
| 16 | Client MAC |
| 32 | Interface version, u16 (6) |
| 34 | Timeout, u8 (30 s) |
| 36 | Reserve mode, u32 |
| 40 | Password-present flag, u32 |
| 44 | Client IPv4 |
| 48 | Trigger port, u32 |
| 52 | Pairing key |
| 100 | Year u16, month, day, hour, minute, second |
| 108 | HostID, u64 |
| 116 | Negated GMT offset in seconds, i32 |

- Pairing key: scanner password via `codePFUCipher`, `"%03d" % (ord("pFusCANsNapFiPfu"[i]) + ord(ch) + 11)` per char. Default: serial's last 4 chars.
- HostID must match ScanSnap Home pairing. `SshResident._getHostId`: MAC << 16, from en1, first other `en1*`, or en0, in order. Development Mac en1 matched plist. `scanner.this_hostid`: first `~/Library/Preferences/com.fujitsu.pfu.ScanSnapHomeSetting.plist` → `Common` → `Wifi Connected Scanner` → `AutoConnectInfo_ScannerInfo` → `HostID`, else compute.
- macOS `getifaddrs` (including psutil) returns `02:00:00:00:00:00` on every Mac. `discovery.hardware_addresses` gets real MAC for HostID via SystemConfiguration `SCNetworkInterfaceGetHardwareAddressString`; `ifconfig` also shows it. Scanner accepts any client MAC. `fujitsu-vens.c:host_mac` derives a locally administered MAC from host UUID to prevent Macs sharing reservations.
- Reply i32 at byte 8: `0` OK, `-3` wrong key, `-4` busy, `-7` wrong HostID. Reservation keyed by client MAC; another MAC gets `-4`.
- Keep-alive (2026-11-23): reservation ends ≈40 s after start regardless of commands unless kept alive via registration packet (u32 BE `1` at offset 4, UDP 52217, as ScanSnap Home). `do_vens_cmd` sends at least every `VENS_KEEPALIVE_SECONDS` (10 s); sensor polling alone insufficient.
- Release (`SsSvcPCWIFITelReleaseScanner`): 32 bytes on 53219, command `0x12`, MAC at 16. Holder MAC only. D6 on 53218 ends job only.
- Registration replies lost while Wi-Fi wakes. Send a round, wait, repeat.

### Search

- ScanSnap Home finds every scanner model via three 32-byte broadcasts (`VENS`, `ssNR`, `V2ss`) to UDP 52217. Client IPv4 at byte 8 required; MAC at 12 optional and omitted by `discovery` to avoid identifier broadcast. Reply port at bytes 20–23 (ScanSnap Home 55264; any port works).
- iX500 reply (132 bytes): `0x10` IPv4, `0x14` ports, `0x1C` scanner MAC, `0x28` `model-serial`, `0x68` product, `0x78` host IPv4, `0x7C` HostID. Last two named development Mac with app connected. Unverified whether they identify paired host while disconnected. Setup prefers this Mac's HostID, accepts others.
- Unauthenticated replies. `discovery` accepts only another host in a searched network with its sender IPv4 and a `model-serial` name. Address following searches only configured scanner's network and prefers the configured address over look-alikes.

### SCSI tunnel

- TCP 53218 write: 32-byte envelope (`len`, `"VENS"`, 1, 0, MAC, 10 zero bytes), `>IIII(cdb_len, read_len, write_len, 0)`, CDB padded to 16 bytes, write data. Reply: 16-byte header (status at bytes 12–15), 24 unused bytes, data.
- Firmware rejects with sense `5/0x20`: TEST UNIT READY, SET/GET WINDOW, SCAN, OBJECT POSITION, SEND, MODE SELECT/SENSE, SEND/READ DIAGNOSTIC, SCANNER CONTROL, ENDORSER.
- Accepted: INQUIRY (incl. VPD `0xF0`), REQUEST SENSE, GET HW STATUS, READ. Vendor names from `SsSvcPCWIFITel*`: d5 StartJob, d8 CancelRead, e9 SetPreReadMode, d4 SetParams (job settings/window descriptor), e0 StartPaper, d6 EndJob, e6 PowerOffTime, e7 GetScannerInfo.
- One 12-byte READ CDB per side: byte 3 `0x02`, back window `0x80`, seq at byte 10. 300 dpi color JPEG, then CHECK CONDITION with EOM/ILI. Empty feeder: e0 sense `3/0x80/0x03`.

## USB Wi-Fi setup

ScanSnap Home `PfuSsWifiTool` static analysis, 2026-11-22. Verified on iX500 that day:

- `GET HOSTID LEN`/`GET HOSTID DATA`: one allowed Mac, this Mac. Setup version opcode `0xA`: `02.02` → opcodes 6 and 7. Opcode 7 current network, 6 visible networks (dBm).
- Physical Wi-Fi switch on, else `SETUP NET START` → `0x81`. Joining (`0x1006`) and allowing a computer (`CLR`/`REG HOSTID`) untested on scanner. Layouts `fujitsu-scsi.h` (`NET_*`, `SD_wifi_*`) and backend `wifi_*`.
- Separate network and Wi-Fi scan HostID list. ScanSnap iOS uses scanner password only. App displays network only; setup adds this Mac if absent, like ScanSnap Home, and discloses the change only if it evicts another computer (owner, 2026-11-22). WPS joins without an app. Settings writes require owner's explicit approval (see owner rules).
- iX500 pairing/network settings over USB only. `PFUScannerIF scn_WifiConnectPC_Register:`, `scn_Wifi_Setting`, `scn_IP_Setting` inert over network. SCSI SEND DIAGNOSTIC (`1D 00 00 LL LL 00`), 16-byte ASCII command, then RECEIVE DIAGNOSTIC RESULTS (`1C`).
- Pair: `"CLR HOSTID ADATA"`, `"REG HOSTID DATA "` + 8-byte BE HostID + 8 zeros. Success `reply[0] & 0x7f == 0`. PfuSsWifiTool clears before registering; ScanSnap Home `DoSetHostID:withDeviceHostID:` deletes all before registering. Every other computer evicted.
- Network session `"SETUP NET START "` … `"SETUP NET END   "`, with `"SETUP NET CMD   "`: `0x1006` SSID/security, `0x1003` IP, `0x1002` name/password, `3` visible APs. Pairing-key cipher with iX500 passphrase table `aQweSrTywuIoppAsFdfGuhjkslZxCcvBAnmqNweRstyuNiopaAsdPfghajKlPzxc`.
- ScanSnap Home Wi-Fi HostID tunnel CDB `DC` only for model `0x32`, never iX500.

## ScanSnap Home Document profile

Scanner captures color only. Mac `SsSvcImgFrmwk.framework` bundles OpenCV/ONNX and runs `PaperCrop`/`AutoSize` → `EraseEdgeShadow` → `DeskewImageWithIPP` → `DetectOrientation3` → `JudgeBlankPage` → `RemovalBleedThrough` → `IsColorMode` → `Gray2Mono`. Color Mode Auto, Mono Level 138, Blank Skip on. Decompile `SsSvcPCWIFIFrmwk` with Ghidra 12.2 (`brew` formula `ghidra`, OpenJDK 25) and REA (`npx rea-agents`, Homebrew Node 26 because asdf pins Node 22.11).

## SANE integration

- SANE drives scanner; `openscansnap.sheet` handles geometry. fujitsu already supports iX500 USB. Wi-Fi changes commands in `set_window`, `object_position`, `start_scan`, `read_from_scanner` via `vens_*`. Decode JPEG to USB-compatible packed RGB in `s->buffers[side]` for shared downstream path.
- `vens_init_model()` disables rejected features, including MODE SENSE/SEND DIAGNOSTIC attach probes and `has_cmd_scanner_ctl` (otherwise 60 s lamp-on retries per batch). `test_duplex_scan_uses_only_wifi_commands` checks zero rejected commands.
- `check_status()` owns busy/REQUEST SENSE/short-read handling for both transports. Residual may only shorten received count; bogus scanner residual wrapped length/crashed `scanimage` (`test_bogus_residual_is_ignored`).
- `vens_decode`: one complete baseline color JPEG per READ, within scanner area at scan resolution; libjpeg warnings (corrupt/missing data) fail.
- `struct fujitsu_wifi_line`: one per `wifi` line, own effective options + last attach status. `attach_one` uses line options, never file-wide globals. `sane_open` retries failed configured line with its options, returns actual status (busy/access denied; no “Invalid argument”). `openscansnap.sane` maps to instructions. Never attach caller-supplied name: unbounded copy and stored password sent to arbitrary host.
- Export transport functions with `sanei_` (`doc/backend-writing.txt`, `make libcheck`). Define `DEBUG_NOT_STATIC` in `fujitsu.c` for `fujitsu-vens.c`; otherwise `DBG` jumps to address 0.
- Idle connection untrusted after 25–30 s (pre-keep-alive measurement). `vens_set_window` reconnects above `VENS_IDLE_MAX`. Wi-Fi cancel via `OP_Halt`; firmware rejects SCANNER CONTROL.
- Backend log rule: omit scanner serial/config-line arguments; serial suffix is default password. Zero plain/encoded passphrase buffers (`wipe`, volatile to prevent compiler elision); all transport command-data dumps through `dump_out`, hidden while `s->secret_out` set. `saneapi.write_text` zeros its buffer; Python strings cannot be zeroed.
- Scanner text arbitrary bytes (SSID/model). `saneapi.read_text` uses surrogateescape for byte-preserving round trips. Display only through `saneapi.shown`.
- `monitor.connection_error` owns actionable libsane-status mapping (busy/refused) for app and CLI.
- `wifi` config keyword reserves distinct protocol; usual `net` would collide with fujitsu fi-series networking.
- No `sane-prefix/`: Homebrew's stock SANE (`bundle.USE_HOMEBREW_SANE`), USB only, device `fujitsu` (stock has no `fujitsu:usb`). Tested on S1500M. `bundle.wifi_capable`: probe `sanei_fujitsu_vens_open`, close handle immediately (retaining it keeps stale SANE configuration across restarts). Stock backend reads only `usb.d` to avoid logging unknown Wi-Fi options. fujitsu defaults to Letter at the model's top resolution; `sane.SCAN_OPTIONS` always adds `--resolution 300`, `--page-height 10000` (clamped to model maximum). Per-model needs in `sane.MODELS` (`sane.Model`, with its name as the scanner gives it: Wi-Fi backend's `scanner-model` option, else `SANE_Device.model` via `saneapi.Device.listed_model`); only facts seen on that model (owner, 2026-12-15). A scan goes to a `sane.Target` (SANE device name + model). Not listed: S1500-like, `--ald=yes` where the backend offers `ald`, `backing_beside`. S1500: `--ald=yes` (without it sends full 876 mm per sheet); no overscan: scan starts at leading edge, ends ≈3.6 mm past trailing edge. With `Model.backing_beside`, `sheet` reads backing from side columns, keeps the full length where no edge is visible (trimming to a paper size lost print); `job.Batch` carries the scan's `sane.Model` to `measure_sheet`; review needs none (recipes hold the crop). `--swcrop` cut 4.7 mm off a front's top, 25 mm off a back's bottom.

## Settings, storage, and failure recovery

| Data | Location |
|---|---|
| Settings and SANE config/credentials | `~/.config/open-scansnap/` |
| Log and debug raw sides | `~/Library/Logs/open-scansnap/` |
| Latest review scan | `~/Library/Application Support/open-scansnap/review/` (`config.REVIEW_DIR`) |
| PDFs | Scans folder |

- `sane.write_config`: `files.private_dir` (0700; reject symlink/other owner on directory or parent), `files.PRIVATE_FILE` (0600), whole-file `files.replace_file` replaces symlink without following. Password from `getpass` or secure menu field; never CLI value.
- Two SANE config writers: monitor (auto setup, address following, MAC discovery), menu (password). `scanner.update` reread/write under `scanner.CONFIGURING` prevents lost edits. Auto setup only on absent file. Damaged file: `sane.configured` raises, never overwrite.
- `~/.config/open-scansnap/config.toml` overrides `openscansnap/defaults.toml`, sole defaults (`config.default_options`). Scans folder, show window on paper load, review after scan, debug, scan options. Menu `config.save` rejects what `config.load` rejects. One lock for monitor load/menu save.
- `version` (`config.FORMAT`) absent → format 1 (0.1.0/0.1.1). Older: `config.load` applies one `_UPGRADES` step per format and saves, except symlink/dotfile manager (in-memory only). Old files must never prevent startup (owner, 2026-11-23). Owner chose writeback despite 0.1.1 rejecting 0.1.2-upgraded files (`version` unknown).
- Newer settings: `_merge` with `reject` skips/logs unknown settings or unsupported values, defaults apply. Refuse save, leave file intact: newer version reads own format strictly and may expect different values. `ConfigError` for unreadable values (thousands of nested levels, `~nobody`), never crash.
- Review record options versioned too (`version` absent before 0.1.2), read via `config.scan_options`. Both formats share `FORMAT`: change any setting/value → bump +1 and add `_UPGRADES` step. `test_the_settings_of_this_format_stay_what_they_are` fixes list. Each version reads own format strictly; unversioned addition breaks previous startup. Refuse newer review record entirely to avoid losing settings on remake; never prune it.
- Partial scan: `sane.ScanStopped` carries finished sides; save them to PDF. Raw sides in temp directory outside automatic cleanup until PDF saved. PDF write failure: move sides next to intended PDF, or leave in temp if destination caused failure. Fallback must not depend on failed resource.

## Page processing

### Crop and deskew

- Full scan, no `--swcrop`/`--swdeskew`. `sheet.find_crop` measures edge tilt and crop box as a `sheet.Crop`; `Crop.apply` on the measured scan reproduces the measured image. Measuring: first/last rows capture backing before/after sheet; estimate tones/noise there. Paper brighter than every backing tone. Sample edge at midpoint between backing/paper levels. Fit each edge by Theil-Sen (median pairwise slopes), robust to stray points/wavy curled edge. Left/right along feed supply tilt; refit for crop. Too few hits or scatter > `EDGE_SCATTER_MM` → omit that edge from tilt/crop; never cut paper. Drop samples starting on paper (edge outside scan).
- Crop evidence: SANE `sanei_magic_findEdges` starts top where both sides show, up to 7 mm inside sheet depending on face/feed direction. iX500 backing ≈234–238; leading edge ramps 1.7 mm on front sensor. ImageMagick `-trim` needs backing-specific tolerance/fails on noisy backing. `pschichtel/auto-crop` missed front paper (2026-11-22); strict RANSAC within 0.2 mm rejected wavy curled edge.
- Scatter evidence (2026-11-23): an edge on paper barely brighter than the backing scattered 18 mm, tilt 0.9° wrong. Initial 2 mm cutoff (few edges) excluded wavy trailing edges, kept backing. 736 edges/27 scans: real ≤3.5 mm, failures ≥10 mm. At 2.25° skew, sheet exceeds iX500 window; right edge mistook 0.3° scan border, output 1.1° crooked.
- Smallest sheet (2026-12-15): on the S1500, only an area 1.8 mm wide was brighter than the backing; crop to it crashed PDF (`ValueError` in `ink_contrast`). `find_edges` drops opposite edges closer than `SMALLEST_SHEET_MM` (50.8 mm, PFU iX500/S1500 minimum document size); side then uncropped across, backing kept.
- Backing (2026-12-23): measured on one end when the other holds paper (a sheet past the scan's end made the paper threshold too high, nothing cropped). Colored pixels (C* ≥`sheet.COLORED_CHROMA`) count as paper: color darker than backing in gray was cut off. 476 edges/242 sides: C* ≤6.1 between backing and paper. Of 268 sides, 18 crops changed, none for the worse by eye. Known gap: stock as light as the backing (241 against 232–238) stays uncropped across; nothing is lost.
- Text sets final deskew; edges only without another anchor (owner, 2026-11-23). Feed may introduce separate slant. Crop/rough deskew → show-through removal → `job.text_turn`/`pages.text_tilt`: Leptonica `pixFindSkew` via ctypes (`openscansnap/leptonica.py`, library bundled with Tesseract). Measure cleaned image when available to avoid back print. Measured on the side as turned upright: lines of a sideways sheet run down the scan (confidence 1.2 across, 9.5 down, and a wrong angle). Not “whichever direction is surer”: one measured a wrong 2.2° at 3.0. Rotate scanned/cleaned alike via `sheet.turned_level` at Leptonica confidence ≥3.0, absolute tilt ≥0.1°. No text: retain edge tilt. As scanned stays whole; respect side's `Options.level_text` (Straighten and crop in effect, Photo excluded).
- `turned_level`: largest upright rectangle inside rotated side keeps paper edges on image border, needed by `clear_edge_marks` and color-strip rules. Margin loss `(half side) × tan(tilt)` (0.7 mm at 0.3°). Keeping entire page reveals diagonal edge shadow from ≈0.5°. Crop cap `pages.edge_band` (3 mm; ≈1.2° on US Letter): 3° uncapped loses 7 mm/side, page numbers/footers. Above cap fill corners with paper; short diagonal shadow possible. `tests/test_samples.py`: stored pages within 0.5°.
- Failed text deskew (2026-11-23): backing treated as ink lines by Leptonica (confidence 12–17, 0.25° error on sparse pages). Turn raw then crop cut two paper corners, kept backing at other two; no edge past ≈4°. Turn before show-through spoiled translation-only alignment, left back show-through. Tesseract `--psm 2` “Deskew angle” read 2.8° as 2.3°, varied 0.3° for six short lines.

### Blank, tone, and color

- `openscansnap/pages.py`: per-page decisions. `NO_INK`, `INK`, `PICTURE_SHARE` documented at definitions; one real iX500 sheet, synthetic noise/pencil line/photo block. Between `NO_INK`/`INK`: keep readable text unless mirrored reads better; if unreadable, keep darker-class share ≥`PICTURE_SHARE`. Measure more real sheets before changing cutoffs.
- Colored ink always prevents blank classification; so does a colored fill (C* ≥`sheet.COLORED_CHROMA`), however little darker than the paper, unlike paper tinted all over. Chosen black and white draws such a fill black. iX500 black print/creases/show-through/paper ≤C* 8 measured; colored ink on one side covered 0.3%, far below `PICTURE_SHARE` (2026-11-23).
- B&W: Tesseract selects global Otsu on scan or `pages.flatten` output (paper-brightness estimate from paper pixels, interpolated under ink at page scale). Reject Sauvola: fold creases 227–247 against 254 became solid black.
- Automatic picks the smallest mode that loses nothing (owner, 2026-12-23): color only with colored ink or a photo; gray when no text reads, black and white loses a surely read word (`SURE_WORD`) on a shaded box (`pages.lost_boxes`), or a picture sits among text (`pictures.py`); else black and white.
- Picture among text (2026-12-23): Leptonica's halftone mask also marks other areas; the share of its area in varying middle tones tells them apart. On various types of scans: pictures 0.26–0.33; other areas ≤0.16, but for shaded boxes that already make a page gray. Leptonica failing → gray, with a warning: nothing is lost. scikit-image's test photos printed into a page (none, 85, 133 lpi, dithered): astronaut, coins always found; camera, coffee, cat about half; dark or flat ones (rocket, moon, brick) missed.
- Shaded boxes (2026-12-23): page-wide Otsu draws boxes darker than it solid black with their dark words, lighter ones white with their white words. Tuned on one printed test sheet (iX500, dark and white words on 12%–100% gray). Not tuned on: 76 other sheets, no mode changed; 36 made-up pages with ruined boxes (4 fonts, 8–18 pt, 85–141 lpi), 35 gray, 1 missed (18 pt, 141 lpi); real sheets scanned after the numbers were set, also with their color removed: gray where words were lost, black and white where none were. Black and white draws the lost boxes by their own level, and `ocrboxes.py` hands them to Tesseract so: more words found on every sheet that lost some, ±1 on the others. A box must be darker than the paper nearly throughout (`FILLED`): dense print passed for one. Paper is the 90th percentile of the shades: the most common shade, or the largest area, was a box on pages it mostly covers. White fields inside a box count toward its shape, not its shade: boxes with 21% white fields were skipped. A box with dark and light print is also read with both cuts together. A word is lost when a cut reads one more word surely and ≥`SURE_WORD` more in all, not when confidences add up to 1 more: a single word reads at 0.93–0.97. Tesseract misses short words in light print, on black and white pages too: boxes are read dark on light (`pages.dark_on_light`), and the plugin compares with the page as Tesseract gets it (`reads_light=False`). Limits varied over 98 sides: `shading.py`; measured at 75 dpi whatever the page's (at 150 dpi, one-line boxes were missed). OCRmyPDF reads one page per core: the plugin measures 600 dpi pages at 300 (0.2 GB per page, not 0.9). `Box.inside` keeps what touching boxes share (cutting it split words) and letters over ≈75 pt, which are darker holes in the shade. Known gaps: light letters that large, seen as white fields; boxes covering over ≈90% of a page; white fields that reach a box's edge and leave less than 0.8 of the rectangle; white print on light gray boxes less than ≈1 mm apart, found as one box. 333 boxes on a page take 4.4 s: no limit on boxes. `Shading` measures a page once. `pages._BOX_READERS`: one pool for all pages, OCRmyPDF's threads included.
- Failed for shaded boxes: Leptonica `pixBackgroundNormSimple` for the whole page (PR #10) erased white words on mid-gray. Otsu inside a box split the printer's dots (words cover ≈5%). Tesseract's `thresholding_method` adaptive Otsu/Sauvola: no more boxes read than by its default, and up to a third fewer characters on other pages. Several cutoffs with Tesseract choosing: made-up boxes read whole, of 269, halfway level 98, best sets 100, any of nine 102.
- `pages.clear_edge_marks`: erase only marks touching edge, within `EDGE_BAND_MM` (iX500 0.9 mm edge-shadow bar/dust). Rejected 2026-11-22: `skimage.segmentation.clear_border` on band erased print near the edge that does not touch it; whole-band clearing clipped print 2–3 mm from edge.
- Color if any ink mark ≥6 pt outside 3 mm edge band has median CIELAB C* ≥10 (`sheet.COLORED_CHROMA`), or Hasler colorfulness indicates photo. Or any colored fill ≥6 pt across, relative to the paper's tint (2026-12-23): fills too pale for Otsu ink measured 7.7 pt, colorless sides ≤1.0 pt. A fill must be colored itself too: black on cream paper differs from its tint. Edge band excludes printer color strips. Colored ink measured C* ≥12.5. Pixel-level rules failed: crease tint/colored ink contaminated reference (2026-11-22).
- `pages.whitened` (Clean up creases and shadows), gray/color only: divide paper brightness/tint per channel, lift grain to white, exclude colored marks from paper estimate. Paper share ≥`PAPER_MAJORITY` required. Empirical six-page cutoff; owner accepted provided uncertain cases stay as scanned (2026-11-23). Too high leaves documents as scanned; too low whitens photo highlights.
- JPEG: gray/color pages quality 75 (default of IJG libjpeg and Pillow) in every scan mode except Photo/As scanned, whatever is on the page; those two 90 (`pdf.NON_DOCUMENT_MODES`), Huffman `optimize` (lossless, ≈5% smaller at 90). 25 sides of various types of scans (2026-12-23): 859 KB per gray side at 90 before, 502 KB now; color 915 → 527 KB. Tesseract reads as much at 75 as at 90 (summed word confidence 5692 against 5674, 5685 uncompressed). Owner compared the most changed spots of four pages, enlarged: no visible difference. Re-encoding PDF JPEGs afterwards (OCRmyPDF `--optimize 2/3`) compresses twice.

### Show-through

- `job.assemble`: per sheet, front/back order (`SIDES_PER_SHEET`), crop both before `showthrough.find_paint`/`Paint.apply` unless `show_through=keep`. `job.SheetSide` carries scanned/cleaned images, turns both alike. `deciding` = cleaned when available for tilt/orientation/language and `prepared` blank/mode/threshold choice. Photo/As scanned judge and produce from scanned side.
- Default `gray-and-color` (owner, 2026-11-23): B&W ink from scanned side, same binarization (`pages.prepare.print_from`). Otsu removes faint show-through; cleaning removed parts of print over dark back ink. Judging raw left heavy mirrored bleed on blank backs; rejudging cleaned could turn gray page B&W.
- `every-page` = 0.1.0 behavior. Menu Processing ▸ Show-through ▸ Remove on gray and color pages / Remove on every page / Keep.
- Cleaner rule in `showthrough` module docstring. `find_paint` returns a `Paint` (RGBA of side size, opaque over show-through) or None if nothing shows through; `Paint.apply` paints it over the side. Mirror back left/right; phase-correlation shift (3–10 px on iX500). Copies overlap other-side ink 73–100%; real crossing marks ≤41%. “Lighter than the other side” protects own text when other side shows only its bleed (2026-11-22).
- Behind a large dark area (2026-12-23): every mark there lies on the other side's ink, so overlap alone removed this side's own ink. A mark is no copy when its original's surroundings should show beyond the noise, and less than half does. Sides without one: ≤0.01% changed.
- Failed 2026-11-22: darkness cutoff based on measured sheet pass-through; fixed spread around back ink (specks still 2–3 px beyond, spread varies 3–10 px per side).
- Soft-edged copy touching print merges into one mark. Whole-mark removal erased letters over ink on the other side (2026-11-23). Seed own print at spots ≥`PERIOD_MM` (printed period), darker than `COPY_DARKNESS` × other side's darkest ink and darker than other-side ink within an ink edge. Paper only reduces darkness; soaked ink ≤1.05× original. Extend through pixels darker than a copy can be there; retain `PRINT_EDGE_MM` of edge.
- Failed simpler rules: >half original darkness retained the cores of soaked ink (8 lost words); keep print only off other ink lost letters along strokes (a sample's `expected.toml` `reads` lists required words).
- Blotch removal excluded (owner, 2026-11-23, “for now we leave the difficult blotch removal out of the product”). Print behind soaked ink: the cleaner proposed 22 spots, 10 bleed/12 own print. Removing only the 10 still damaged letters and missed a print-dark blot.
- Ollama 2026-11-23: qwen2.5vl 7B/gemma4 26B could not locate marks (repeated/empty boxes). Numbered spots: gemma4 agreed with manual review 17/22; qwen2.5vl marked all bleed. Bare-paper specks theoretically removable via back position and Tesseract character protection for periods/dots. Blot on letter requires letter shape.

### OCR and orientation

- Only `pages.turned()` rotates upright; OCRmyPDF never rotates. `pages.Detection` caches one Tesseract OSD per side, used for language and turn.
- Turn (2026-12-23): Tesseract's proposal was right on all 26 sides × 4 directions with text; it was discarded because `--psm 3` reads sideways lines as well as level ones. Compare characters read in one block of level lines (`--psm 6`): right direction 1.7–4.9× the others. Word counts fail (many short sure words sideways). Under `LEAST_TEXT` characters read: no direction, whatever turn is proposed: the sheet's other side decides.
- Script (2026-12-23): OSD can name another script for Latin text or for pictures, and its confidence does not tell (0.98–2.25 for one page by direction). Keep another script only if more characters read in its languages than in English; 14 bundled non-Latin languages read ≥1.5×. Languages by paragraph, each ≥`LEAST_SHARE` of the letters: a sheet can need several, but a line in each of many must not make a page be read in all.
- Default `auto` (owner, 2026-11-23): `job.language_of` before orientation/reading. `languages.detect`: script via OSD, non-Latin kept as above; then a single installed candidate wins; otherwise py3langid (BSD) names each paragraph's language among the script's (Latin OCRed in English). Read simplified/traditional Chinese and Indonesian/Malay together (identifier cannot separate reliably). Unknown side uses English for page preparation. PDF text layer uses detected languages from retained pages, English if none. `options.AUTOMATIC_LANGUAGE` alone in setting; `pages.prepare` requires resolved side language.
- `tests/test_languages_all.py` renders UDHR Article 1 for each bundled language; require correct detection; needs build language cache. `tests/test_samples.py` checks hand-verified phrases on corresponding PDF pages. Confidence varies by Tesseract version on same image; compare candidates within one engine, verified PDF text across versions.

## Review

- Owner, 2026-11-23: window after PDF, all sides incl. omitted blanks, storage status. “Store as” applies to every selected side: Automatic, Black and white, Gray, Color, Photo, Leave out; As scanned available on As scanned batch. Omitted side shows “Not in the PDF”; selecting any mode restores it, including scan's own. Update PDF replaces PDF in place.
- `window.review_after_scan` controls automatic open. Review checkbox/menu “Show review after each scan” share it; open manually via Review last scan… (see menu rules).
- `review.Store` in `config.REVIEW_DIR` (`files.private_dir`): latest plus held scans, raw lossless PNG (6.6 MB/side; JPEG ~5× smaller but may flip Automatic on remake), every page made, paints, thumbnails, `scan.json` (`review.LAYOUT` 2: per side scan recipe, current recipe where different, PDF's sides in order). Layout 1: measure from raw sides on the page thread when requested. Before format 3 assume iX500. Preserve unknown or damaged records.
- Review makes each page once. Measuring is slow (paper 0.9 s, show-through 3.5 s/side, language 1.2 s); applying is cheap; storing (`pages.prepare`, ≈2 s) is the only work a mode change needs. Scan records a `job.Recipe` per side: `crop` (`sheet.Crop`), `tilt` (text tilt, measured in every mode whenever the scan crops), `turn` (per sheet by `job.sheet_turns`, never recomputed in review), `options` (scan's options with side's mode, `remove_blank`, language), `told` (`job.language_of` result; None when Automatic could not tell, so the side adds no language to the PDF's, `job.pdf_languages`). Every page: `Crop.apply`, `Paint.apply` where `job.removes_show_through`, `job.levelled`, `job.store_side`. Scan works in memory; `review.Store.page` rebuilds from stored scanner side, so a review page equals the scan's page in that mode.
- Store keys results by inputs (`job.key_of`: first 16 hex digits of SHA-256 of canonical JSON). Page and result file (mode, method, or blank) keyed by recipe; paint keyed by both crops. Both keys include processing version. Saved pages retain their version. Result records what recipe makes, not inclusion; record's `pages` say that. Options remove show-through but scan kept it (Photo side stored as B&W): measure paint once from both sides, as the scan would.
- `Store.page` returns a Future, makes each page once on the store's single `page` thread: share pending work, validate cached files on that thread and rebuild damaged entries from raw sides. Window requests every changed side (shown side first) and polls; `make_pdf` waits on the same futures. Window cancels an unstarted page job when its side changes again or window closes, not during update (update may wait on it) or selection moves. OCRmyPDF still reads every page per PDF (≈1 s/page).
- Prune on keep/start. Keep latest and held scans; remove if PDF deleted, count unreachable PDF folder as present. Skip unreadable records so later versions can read them. Startup survives prune failure. Only own folders, never through symlinks; never touch the Scans folder: a staged PDF (`.scan_…-*.pdf`) left there by 0.1.7 or before may be the only copy; log/leave failed removals. `hold`/`prune` one lock to protect scans opening for review.
- Choosing a mode gives the side its scan recipe stored in that mode (`Recipe.stored_as`, kept even when blank); scan's own mode gives back the scan recipe, unless the scan dropped the side as blank. Leave out restores the recipe the PDF has. Crop, show-through and sheet turn follow batch settings; choice controls storage.
- Update PDF on PDF thread via `Monitor.queue_pdf` (`Future`): `Store.make_pdf` builds from the store's pages as a scan does (`job.make_pdf`), `files.replace_with` replaces PDF once (keeps permissions/group/ACL/Finder tags/creation date), then writes record. Refuse moved/deleted PDF; review keep failure never fails PDF.
- PDFs replaced with `replaceItemAtURL`, new file made in `NSItemReplacementDirectory` (same volume, outside the folder). No `NSFileCoordinator`: `filecoordinationd` mistook ≈0.5% of the short processes that used it for suspended extensions (`runningboardd` kept 528 dead extensions' entries after 40 days up; one matched the reused process ID) and they were SIGKILLed; none of 20,120 uncoordinated replaces (macOS 27.2.1, 2026-12-22). Staging file beside the PDF plus `os.replace` lost PDFs in iCloud Drive folders (2026-12-13 to 2026-12-22, five updates): PDF gone, new PDF left under its staging name with the `hidden` flag, no error. Likely iCloud took the staging file for a new document and reconciled the rename as a deletion; not reproduced on demand. 300 replaces each on APFS, HFS+, ExFAT, FAT32 disk images: PDF never missing to a polling reader (2026-12-23). A failed replace may leave the old file in a temporary place (`NSFileManager.h`; not observed: read-only folder, locked file, deny-delete ACL all left it at its path; the ACL, copied to the new file, also stops the temporary folder's removal). The error's path is decomposed Unicode: compare files, not paths. If the error gives its location, `files.replace_with` moves it from there back to the path; if it gives none or that move fails (also: Scans folder renamed meanwhile), the temporary folder stays and the message names it. macOS likely empties that folder at startup (`dirhelper` strings, folder dates; not tested). Status line and panel detail cut long errors; tooltips hold the full text. Group and its permissions kept only when the user is in that group. Symlink at the path: refused, not followed. Mode 0444 PDF: refused (`os.replace` replaced it).
- Preview reflects chosen mode even during Update PDF; old page made change look undone (owner, 2026-11-23). While a changed page is made, preview shows the side as the PDF has it, spinner over page; made page shows at once. Update owns status line while running; preview started before it ended cannot write status (`reviewwindow.Preview.reports`).
- List rows separated by lines/shading: storage first, small gray side number last. `let_go` empties list and scan on close; late AppKit redraw previously crashed with row from released scan (2026-11-23). `windowWillClose_` sets `closed`; minimizing remains open. Window keeps scan during update; review for new scan waits for menu.

## Logging, threads, and shutdown

- `logs.to_file` setup, `logs.py` format. Prefix: ISO 8601 local time with ms/UTC offset, thread (`scanner`, `pdf`, `page`, `MainThread`), PDF name via `logs.for_scan`, side `#N` via `logs.for_side`. Outside scan/library-owned threads (e.g. OCRmyPDF): `-`.
- `logs.timed`: start/duration of scan, PDF creation/write, keep for review, Update PDF, each page made in review. Per-sheet elapsed; one line per side for mode/language/turn/text tilt. `scanimage` output DEBUG; failure last 20 lines WARNING.
- Python/native stderr to same log. AppKit-called Python exception exits app; traceback only diagnosis. Rotate at startup only, ≥5 MB, `.1`–`.3`; runtime rename leaves stderr on old file.
- Debug menu/`debug` logs DEBUG and keeps raw sides in `~/Library/Logs/open-scansnap/raw/<scan>/`. Reproduce scans offline; crop/crease/color fixes came from these raws.
- User actions to `openscansnap.user` (`logs.USER`), hooks only, no individual handlers. `activity.App` `NSApplication` subclass intercepts `sendAction_to_from_` (`activity.logged`): menu path; close button `window close button`; other button title/tooltip; popup selected `representedObject`. Skip AppKit gestures and popup-owned menu items (duplicate popup action). `activity.answer` runs all `NSAlert`s/logs selected button; monitor logs scanner button. Never dump control contents (password fields, Wi-Fi SSID popup titles). `config.save` logs saved settings. Call `activity.App.sharedApplication()` first in `menubar.main`; earlier plain `NSApplication` singleton prevents action logging.
- `job.scan` on scanner thread; `job.finish` on second monitor thread frees scanner immediately. Quit waits for PDFs, including logout, Apple event, Sparkle relaunch. `MenuBar` delegate `applicationShouldTerminate_` → `begin_quitting` → `NSTerminateLater`; refresh timer in common run-loop modes replies once after completion (`QuitState` running/finishing/done). Before 0.1.2 external quit lost in-progress PDFs and left Wi-Fi reserved until timeout (2026-11-23).
- Under `uv run` (testing, owner 2026-12-22: keep simple, no uv-specific handling): Ctrl-C/SIGTERM/SIGHUP quit as Quit; handler only records the signal, `refresh_` quits; once quitting, next signal forces. `scanimage` and `pages.tesseract` run in own process group, so a terminal's Ctrl-C reaches neither; CLI forwards one SIGINT to `scanimage` (second aborts it before job ends), complete sides become the PDF. App PDF thread blocks SIGINT, SIGTERM and SIGHUP. OCRmyPDF children inherit its mask. CLI cancellation after a partial scan exits 130.
- On owner's Mac, `osascript -e 'tell application "Open ScanSnap" to quit'`, wait for natural exit regardless of PDF duration. Never kill; mid-PDF kill lost scan (2026-11-23).
- Tests never touch owner's settings. `test_config` substitutes `config.PATH`; `load`/`save` resolve at call. Menu/CLI mock `config.load`/`config.save`. Real config + debug once wrote test scans to owner's raw folder (2026-11-23).

## macOS app and scanner controls

- Follow owner's `~/src/cannonball` pattern (`cannonball/menubar.py`, `status.py`, `localnet.py`, `services.py`, `packaging/macos/`, `.architecture/history/2026-11-20-macos-local-network.md`): hash-pinned plain PyObjC, no `rumps`; one `LSUIElement` app, worker thread, frozen status snapshot replaced under lock, minimal menu. No launchd agent: macOS denied Local Network without prompt. Trigger prompt via UDP connect; login via `SMAppService.mainAppService`; bundle `NSLocalNetworkUsageDescription` and `en.lproj/InfoPlist.strings`. Terminal tests prove Terminal's permission only, never the launched program's.
- Sensor probe 2026-11-22: SANE `scan` via GET HARDWARE STATUS works on Wi-Fi. Any press = one `scan = 1` reading at 0.2 s polling; handle rising edge. `page-loaded` rises on paper insert. No ScanSnap Home push (`55265`, `SsSvcPCWIFISCTriggerController`). Read in-process via ctypes/`sane-prefix` libsane; `python-sane` sdist only, project installs wheels only. Close handle before `scanimage`; both reserve scanner.
- USB preferred when plugged (`monitor.Connector`); backend opening `fujitsu:usb` must not connect to Wi-Fi. No window on scanner open. Non-activating floating panel with large Scan button and scanner state.
- Owner's icon: Futura Bold “S” template, distinct from ScanSnap's slanted S. Same-size Wi-Fi/USB mark; small `!` replaces mark for busy/refused/unusable/unconfigured/damaged config/PDF failed or saved with issue (2026-11-23). Dim S whenever scanner unusable, with or without alert (`menubar.Icon` on/`Mark`, `icon_of`); shimmer during scan/PDF (`menubar.working`, owner 2026-11-23).
- Sentence case (“Show window when paper is loaded”, “this Mac”) per owner, 2026-11-22. Menu groups, in order:
  1. Status, no Last scan line. While making PDFs: “Processing 3/13… Ready to scan again.”
  2. Scanner model/firmware (⚠ if newer, link PFU downloads); on USB, its Wi-Fi network.
  3. Scan; Review last scan… (disabled from scan start through PDF save, owner 2026-11-23); Scanner password… if refused; Set up Wi-Fi… on USB.
  4. Scans folder.
  5. Scan mode, Quality, Processing.
  6. Show window when paper is loaded, Show review after each scan, Debug mode.
  7. About (native window, icon/version/project link/Buy me a coffee image button, owner 2026-12-07), Check for updates, Quit.
- Settings choices (owner, 2026-11-22): most processing by default, each switchable. As scanned is post-processing off. One mode menu prevents contradictory combinations. Quality Draft/Standard/High in order (ScanSnap Best fell below Excellent). Cap scan quality at 300 dpi until proven higher Wi-Fi capture; upsampling adds no detail.
- `options.MODE_FIXES` sole per-mode overrides of settings. `Options.in_effect` applies; `Options.fixed_by_mode` displays effective settings, disabled. `menubar.PROCESSING` ordered switch/value-submenu table builds `MenuBar.processing` via one loop. Settings snapshot at scan start, held through PDF save.

## Build, updates, release

- Sparkle 2 (MIT); `updates.updater()` loads bundled `Sparkle.framework`. `SUFeedURL` points to newest GitHub release's `appcast.xml`. `scripts/build-macos.sh` calls `generate_appcast`; sign with Keychain account `open-scansnap`, public key `SUPublicEDKey` in spec. Private key only owner's login Keychain/password manager; installed copies cannot update if lost. Release images require notarization and stapling.
- DMG (owner, 2026-11-23): app left, arrow, Applications right, name above. dmgbuild (MIT, pinned `packaging/macos/dmg-requirements.txt`, separate env) uses `dmg_settings.py`. `dmg_background.py`: 1×/2× in one TIFF. `dmg-tools/sync` satisfies GNU-style `sync`. `check_dmg_layout.py` validates mounted image before signing.
- Release only with owner authorization. Follow [RELEASE.md](RELEASE.md) on the signing Mac. Use the Open ScanSnap Keychain profile. Never commit credentials.

## Rejected approaches

- Standard SANE scan commands over Wi-Fi: firmware rejection (see SCSI tunnel).
- Hand-tuned thresholds/fixed edge band from one sheet: owner rejected.
- `--swskip`: absolute darkness percentage makes paper tone decide blankness.
- Otsu effectiveness η alone for blankness: uniform tone spread scores 0.75; gray backing looks like ink.
- Fixed orientation confidence 14 (OCRmyPDF default): sparse pages below threshold. Compare reading before/after turn.
- unpaper with or without OCRmyPDF: edge-shadow bar remains; mask scan shifts content.
- ImageMagick `-trim`: noisy backing, see crop evidence.
- ScanTailor Advanced: no CLI or Homebrew formula. NAPS2 CLI: no blank-page option.
- Upstream Python VENS client (bramheerink/scansnap) removed; SANE transport supersedes it.
