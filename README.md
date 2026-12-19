# Why the vivo X300 Ultra caps LTE/NR Carrier Aggregation at 3 — a modem RF reverse‑engineering report

A deep, read‑only (plus one authorized, reversible write) investigation into why this phone advertises at most **3 aggregated carriers** on a network where other flagships run 4–5, traced from the Android framework down to the signed, TrustZone‑authenticated RF combo table baked into the modem image — and a demonstration, with runtime proof, that the limit is sealed below the bootloader.

> **Status:** independent educational / defensive research on the author's own device. No secure‑boot bypass, no exploit, no uplink‑power change. The headline result is a *negative* one: the ceiling is cryptographically sealed and **cannot** be lifted on a retail unit.

---

## Contents

1. [TL;DR](#tldr)
2. [The question](#1-the-question)
3. [Device & environment](#2-device--environment)
4. [Scope, ethics & safety](#3-scope-ethics--safety)
5. [Primer: how CA capability is assembled on Qualcomm](#4-primer-how-ca-capability-is-assembled-on-qualcomm)
6. [Elimination chain — ruling out the easy answers](#5-elimination-chain--ruling-out-the-easy-answers)
7. [The provisioning layer in depth](#6-the-provisioning-layer-in-depth)
8. [The EFS2‑over‑diag channel](#7-the-efs2-over-diag-channel)
9. [The write experiment (authorized)](#8-the-write-experiment-authorized)
10. [The runtime proof (QShrink F3)](#9-the-runtime-proof-qshrink-f3)
11. [The limiting data: `res.dat` field 7.3](#10-the-limiting-data-resdat-field-73)
12. [Uplink CA and EN‑DC](#11-uplink-ca-and-en-dc)
13. [Provenance — who sets it first](#12-provenance--who-sets-it-first)
14. [Can it be changed? (TrustZone / signing)](#13-can-it-be-changed-trustzone--signing)
15. [Is the hardware physically incapable? — unproven](#14-is-the-hardware-physically-incapable--unproven)
16. [Empirical cross‑device comparison](#15-empirical-cross-device-comparison)
17. [Practical conclusions](#16-practical-conclusions)
18. [Two investigation threads (credits)](#17-two-investigation-threads-credits)
19. [Tooling](#18-tooling)
20. [Appendix A — EFS2 diag protocol reference](#appendix-a--efs2-diag-protocol-reference)
21. [Appendix B — notable non‑CA EFS findings](#appendix-b--notable-non-ca-efs-findings)
22. [Appendix C — reproduction notes](#appendix-c--reproduction-notes)
23. [Appendix D — glossary](#appendix-d--glossary)
24. [References & disclaimer](#references--disclaimer)

---

## TL;DR

- The "max aggregated carriers" for CA is **not** in Android `CarrierConfig`, the ROM, the region, the SIM‑mode config, or any writable EFS NV. It lives in the **modem**.
- Per‑operator CA combos are added at runtime from the Qualcomm MRE database **`/mdb/lte/plmn2cacombos_lte.mdb`**, layered over an **RF‑derived base set**. The test network's PLMN had **no entry** there.
- We built a read/write channel to modem EFS (**EFS2‑over‑diag**), reverse‑engineered the MDB container, and — with the device owner's authorization — **wrote a cloned CA‑combo entry** for the test PLMN. Read back byte‑exact; survived reboot.
- **Result: still 3 carriers.** The advertised `UE‑EUTRA‑Capability` was byte‑identical before and after.
- The modem's own debug log explains why: the MDB entry **was consumed** (`MDB: Found CA combo string … length 2363`), but the RF layer then **rejected the richer combos** (`PM String: Band map mask is not supported by RF`, ×72).
- Root cause: the RF combo table is **`res.dat` field 7.3** — a fixed array of **238 combos × 50 bytes, max 3 distinct bands** — loaded at modem boot. Byte‑identical across all RF‑card variants. Its integrity is enforced by **TrustZone (QTEE/PIL) against hardware‑fused keys**, independent of the bootloader lock.
- **Not changeable on a retail unit** — not even with an unlocked bootloader. BL unlock only disables Android Verified Boot (AVB); it does not disable modem authentication. You'd need the OEM modem signing key.
- Honest caveat: *"the silicon physically can't do 4 bands"* is **not proven**. The chipset and sibling RF boards do 4–5 bands; this board's RF card was authored and lab‑validated for 3. Config vs. hard physical limit is indistinguishable from the data.

---

## 1. The question

A vivo X300 Ultra, on a particular mobile network, consistently aggregates **3 carriers** (e.g. B3 + B1 + n28). At the same location and network, a Samsung Galaxy S25 Ultra reaches **4**, and an older iPhone more. All are flagships with capable modems. Why the asymmetry — and is the limit something changeable on the vivo?

The investigation took the question seriously at every layer rather than assuming "hardware," and the answer turned out to be both more specific and more final than expected.

## 2. Device & environment

| Property | Value |
|---|---|
| Model | vivo X300 Ultra (originally a China SKU, owner‑converted to global firmware) |
| SoC | Snapdragon 8 Elite Gen 5 — `SM8850` "Kaanapali" |
| Modem | Snapdragon X85 (`MPSS.DE.9.0‑02004.5‑KAANAPALI`) |
| RF board ID | **0547** (RFC variants 1 / 2 / 3) |
| RF front‑end | Maxscend `mxd8548` tuners (ant 12/13), Qorvo `qm13544` (ant 24), `QPM8590/8580` PAs, `QDM6303/7577/5679/2370` + ~19 LNAs, Murata / Smarter Micro switches |
| OS | Android 17 |
| Boot state | bootloader **LOCKED** · verifiedbootstate **green** · vbmeta **locked** · SELinux **enforcing** |
| Root | temporary **KernelSU** (ADB root; **drops on every reboot** → back to uid 2000) |
| SIMs | dual‑SIM, DSDA‑hybrid |

> All device identifiers (serial, IMEI, IMSI, ICCID, subscriber identities) are deliberately omitted. Shell snippets use `$ANDROID_SERIAL` as a placeholder.

**A note on "converted" firmware:** the unit began as a China model and was flashed to global. This matters only because it left verifiable China‑origin artifacts in EFS (see [Appendix B](#appendix-b--notable-non-ca-efs-findings)); it is **not** the cause of the CA limit (the modem image is a unified global+China build carrying RF configs for six vivo boards, and conversion swaps partitions, not the per‑board RF card).

## 3. Scope, ethics & safety

- Everything is on the **author's own device**, to learn how the radio stack is provisioned.
- The work is **read‑only** except for **one** modem‑EFS write that was (a) explicitly authorized by the owner, (b) reversible (original backed up; the write is inert), and (c) touched **no** signed partition.
- **No secure‑boot bypass** was attempted; the central finding is precisely that the limiting data is cryptographically sealed.
- **No uplink TX‑power change** (e.g. raising `Plimit` or Power‑Class‑2 whitelisting) was performed — that is a regulatory/SAR line.
- EFS contains subscriber identifiers; dumps were kept local and **no identifier content appears in this document**.

## 4. Primer: how CA capability is assembled on Qualcomm

On a modern Qualcomm stack, the carriers a UE can aggregate are expressed in its `UE‑EUTRA‑Capability` / `UE‑MRDC‑Capability` ASN.1, as `supportedBandCombination(Reduced)` lists. Those lists are built in the modem (`lte_rrc_cap_*`) from two inputs:

1. **An RF‑derived base set** — the combos the RF front‑end is declared able to tune, read by the RF driver (`rflte`) from the board's **RF card** data at boot.
2. **Per‑operator "external" combos** — added from Qualcomm **MRE databases** (`/mdb/…`) when the serving PLMN has an entry, and/or from the active **carrier profile** (`mcfg_sw.mbn`).

Every candidate combo is then filtered against the RF **band‑map mask** (what can physically be tuned simultaneously) before it is advertised. Nothing in Android above the RIL participates in choosing combos; the OS can only enable/disable CA wholesale.

This primer frames the elimination chain: to raise the ceiling you must change one of those modem inputs, and the question is which one — and whether any of them is writable.

## 5. Elimination chain — ruling out the easy answers

Each candidate was eliminated with on‑device or in‑firmware evidence.

### 5.1 Android `CarrierConfig` — not here
`CarrierConfigManager` has no CA‑combo or max‑CC key. Confirmed live (`dumpsys carrier_config`) and against AOSP docs. For the test operator the config was generic AOSP defaults (no vendor overlay), yet CA still ran — because CA is modem‑internal.

### 5.2 Carrier profile `mcfg_sw.mbn` — empty for this operator
The active profile for the test PLMN carries an **empty** `<ca_band_combos string="">` and **no** `cap_control_nrca` items. A scan of **all 367** shipped `mcfg_sw` profiles showed:
- ~26 operators have NR‑CA 4×/5× enabled (US/CA/AU/various EU majors);
- 46 operators carry explicit `ca_band_combos` lists up to **9CC** (e.g. a 9CC LTE combo for one LATAM operator; 7CC for several EU majors).

So the **silicon is not the ceiling** — it runs 4–5‑band CA for other, IOT'd operators. The test market simply has no CA profile.

### 5.3 Region / OEM folder — no radio keys
`/oem` carries region sub‑dirs (HK/RU/MY/…); diffing them shows they differ only in Google client IDs, country, and tier — **zero** radio keys. Region never touches the modem combo set.

### 5.4 SIM mode (SS / DSDS / DSDA) — ruled out empirically
The four `mcfg_hw` SIM‑mode configs differ only in SIM/policyman items (num_sims, slots, concurrency), not CA. Disabling the second SIM and re‑capturing produced a **byte‑identical** advertised capability.

### 5.5 `policyman` / EFS NV — no CA knob, and the XML isn't even parsed for combos
A full EFS sweep found no CA‑cap NV. Decompiling the modem's **policyman tag‑dispatch table** (35 entries) showed handlers for band/RAT/SIM/voice/IMS/timer elements but **no `ca_band_combos` / `ca_combo_operators` handler at all**. A runtime‑written `carrier_policy.xml` with CA combos is therefore never parsed — which is why an earlier XML write experiment (§17) had no effect. Policyman governs band *availability* and RAT, not CA combos.

### 5.6 RF‑card variant — irrelevant (combo table identical)
Board 0547 ships RFC variants 1/2/3, selected by hardware ID at boot. The CA combo table (`res.dat` field 7.3) is **byte‑identical** (`sha fae6ab71…`) across all three; variants differ only in calibration and a handful of concurrency‑matrix entries. So the loaded variant does not affect CA, and the exact live variant (not readable from EFS, and requiring a boot/SSR capture to log) is moot.

**What remains:** the modem's own combo tables — the MDB (provisioning) and the RF base set.

## 6. The provisioning layer in depth

### 6.1 The two sources
- **RF base set** — from `res.dat` (see §10), logged by the modem as `num ca combos from rf: 238`.
- **Per‑PLMN external combos** — from `/mdb/lte/plmn2cacombos_lte.mdb` (and `…/nr/…`), added only when the serving PLMN has an entry (`First external band combo … being added`).

Per‑market LTE MDB entry counts (live device): FR 11, DE 8, ES 6, IT 4, CZ 3, UK 3, PL 1, HU 1, AT 0, and the **test market 0**. Launch markets where vivo runs carrier IOT are populated; others are not.

### 6.2 `plmn2cacombos_lte.mdb` container format (reverse‑engineered)

```
0x00  "\x01\x01" "Qualcomm"  padding
0x1c  format version 0x01010200
0x20  name hash (0xcb110005 for plmn2cacombos_lte)
0x24  data version  (per-file, e.g. 47; NOT content-derived)
0x28  build timestamp (Unix-epoch-ish; NOT a checksum)
0x2c  0
0x30  chunk0 comp_len (u32) │ 0x34 chunk0 uncomp_len (u32) │ 0x38 chunk0 zlib …
      chained [u32 comp][u32 uncomp][zlib] chunks  (46 chunks → ~116 KB)
```

There is **no content checksum** — integrity is zlib's own per‑chunk adler32. This was proven by harvesting a dozen sibling MDB containers from the modem image and showing the `0x28` field decodes as build *dates*, with two co‑built files sharing a value. (Consequence: a well‑formed custom MDB is not crypto‑rejected at the container level — the wall is elsewhere, see §10.)

### 6.3 Block 0 and the value→offset→ASCII pool
The decompressed payload begins with a block of **8‑byte entries** `[PLMN TBCD (4B)][value (u32)]`. The `value` is a **byte offset** into a suffix‑merged ASCII combo‑string pool that follows. Combo strings are human‑readable Qualcomm notation:

```
28A-7A-3A-1AA-mAll ; 7A-3A-1AA-mAll ; …
   └ band └ bandwidth-class letters, one per component carrier ("AA" = 2 CC intra-band)
```

The pool is **suffix‑merged**: a shorter operator's list is the tail of a richer one, so many PLMNs point at overlapping offsets. Example (one provisioned market): several of its PLMNs share offset X, while its anchor PLMN points a few KB in, at a block beginning `28AA-7A-5A-3A-1A-mAll;…` (a 4–5‑distinct‑band set). This is the data that, if it existed for the test PLMN, *would* offer 4+ band combos — which is exactly what the write experiment supplied.

## 7. The EFS2‑over‑diag channel

### 7.1 Why diag
The modem EFS partitions (modemst1/2, fsg) are **encrypted at rest** — header magic `IMGEFS2`, byte entropy ≈ 8.0, every value present — with a TZ/hardware‑bound key. They cannot be parsed from a raw `dd`. They *can* be read/written **through the modem**, which performs the crypto, over the **EFS2 diag subsystem** (`DIAG_SUBSYS_CMD_F=0x4B`, `SUBSYS_FS=0x13`).

### 7.2 Transport & orchestration
USB diag is disabled on this build (`vusbd` off, `ro.vivo.disable.vusbd=1`), so the transport is the on‑device **`/vendor/bin/diag_socket_log`** bridge (diag ⇄ TCP), reached from a host via `adb reverse`:

```
host  (EFS2 client, TCP server)  ⇄  adb reverse  ⇄  phone: diag_socket_log  ⇄  diag-router  ⇄  modem EFS2
```

The client *listens*; the phone bridge *connects out* to `127.0.0.1:PORT`, which `adb reverse tcp:PORT tcp:PORT` tunnels back. Canonical sequence:

```
adb shell /vendor/bin/diag_socket_log -k            # kill any stale bridge (critical)
# start host listener on 127.0.0.1:PORT
adb reverse tcp:PORT tcp:PORT
adb shell /vendor/bin/diag_socket_log -a 127.0.0.1 -p PORT -r 3   # attached, no nohup
# … do EFS2 ops …
adb shell /vendor/bin/diag_socket_log -k ; adb reverse --remove tcp:PORT
```

> **Gotcha that cost real time:** only one `diag_socket_log` can own the diag‑router. A stale/backgrounded bridge silently holds it, and every subsequent `HELLO` fails. The fix is the built‑in `-k` (kill existing instance) before each run, and never backgrounding the bridge.

### 7.3 Protocol & capabilities
Established on this device:
- EFS2 **file ops are not Secure‑DIAG‑gated** this generation (NV‑item writes elsewhere are). Root + the socket suffices — **no signing key, any file size**.
- Full opcode map and wire formats are in [Appendix A](#appendix-a--efs2-diag-protocol-reference).

### 7.4 Directory enumeration & the full dump
EFS2 exposes `OPENDIR/READDIR/CLOSEDIR`. `READDIR` returns one entry per incrementing `seqno`:
```
dirp(4) seqno(4) errno(4) entry_type(4) mode(4) size(4) atime(4) mtime(4) ctime(4) name…\0
```
`mode & 0xF000` distinguishes directory (`0x4000`), symlink (`0xA000`), and file/item‑file. A recursive walk from `/` produced a complete tree: **1431 files** (961 regular + 470 item‑files) + 5 symlinks, ~1.7 MB of content — the authoritative offline copy used for the rest of this analysis (`tools/efs2_dump.py`).

## 8. The write experiment (authorized)

With the owner's explicit authorization:

1. **Backup:** pulled the live `plmn2cacombos_lte.mdb` via EFS2 (full, untruncated).
2. **Patch (offline):** repointed a spare block‑0 entry to the test PLMN (TBCD `10 f0 22 00`), with its `value` set to a provisioned operator's 4–5‑band combo offset; re‑emitted the affected zlib chunk and kept the rest verbatim; bumped the `0x24` data‑version byte so the modem would treat it as changed. Re‑parsed clean (all chunks decompress; target entry present).
3. **Write:** `install` over EFS2 (`put` + read‑back compare) → **byte‑exact PASS**; `sync` reported *flushed to flash*; survived reboot (re‑read confirmed persistence).
4. **Safety net:** a throwaway write to a scratch path (`/mdb/zz_wtest`) first proved write→read‑back‑exact→unlink→confirm‑gone.

**Outcome — still 3 carriers.** Parsing the advertised `UE‑EUTRA‑Capability` before vs. after (`tools/parse_uecap.py`):

```
baseline : 81 combos   distinct-band histogram {1:24, 2:36, 3:21}   max 3 bands
after    : 81 combos   identical list
```

No change at all in what the network sees. That negative result is what the runtime trace then explained.

## 9. The runtime proof (QShrink F3)

### 9.1 QShrink basics
The modem emits debug (F3) messages in **QShrink** form — a hash plus packed args, with the format strings stripped to a separate database. Resolving the hashes against the firmware's string DB (`tools/qmi_re/offline/f3_records.py`) recovers readable, file‑and‑line‑tagged messages.

### 9.2 The decisive trace
Captured on the serving PLMN immediately after the write:

```
lte_rrc_mdb.c          Open plmn2cacombos MDB successfully
lte_rrc_mdb.c          MDB: Found CA combo string from MDB, length(2363)      ← our entry WAS consumed
lte_rrc_cap_ca_mgr.c   num ca combos from rf: 238                              ← RF base set
lte_rrc_cap_ca_mgr.c   num combos in db = 215
lte_rrc_cap_ext_config.c  PM String: Band map mask is not supported by RF       ← fired ×72
lte_rrc_cap_ca_mgr.c   Max DL CC = 4, Max UL CC = 2
```

### 9.3 Causal confirmation
This distinguishes "not delivered" from "delivered but filtered":
- In captures where the MDB lookup returned **not found** (e.g. the un‑provisioned second SIM's PLMN, and the pre‑write state), **zero** "band map mask" rejections fired — there was nothing to add.
- Only once our entry was **found** did the 72 rejections appear.

Therefore the 72 rejected combos are *our* provisioned combos, dropped by the RF band‑map check. **Provisioning works; the RF band‑map is the gate.** The relaxed/debug flags that exist (`check_non_advtzd_combo`, relaxed‑mode advertise) were already permissive in the capture, so the gate is not a software toggle.

## 10. The limiting data: `res.dat` field 7.3

### 10.1 The RF‑card config chain
The RF base set is produced from the board's RF card config `rf_config_0547_<v>_0.mbn` inside the signed modem image. That `.mbn` is an ELF container; a zlib blob `res.dat` decompresses to a ~230 KB schema‑less protobuf. We confirmed the `res.dat` *inside the signed `.mbn`* is **byte‑identical** to the standalone RFC file `v1_rfc_0547_1_res.dat` (`sha ef56aa53…`) — i.e. signing freezes the RF‑card tool output verbatim.

### 10.2 `res.dat` field map (top level)
```
field 1    4 B      header
field 2    597 B    (unused at top; see 7.2 below for the RF-resource matrix)
field 3    2017 B   per-band RF path/bw
field 4    166422 B bulk per-band calibration
field 5    26488 B
field 6    13486 B
field 7    21769 B  ← the CA-relevant area
```
Within `field 7`:
```
7.1  1884 B   per-band RF path/bw table
7.2  597 B    56-entry concurrency / resource bitmask matrix   ← source of "band map mask"
7.3  11900 B  the LTE CA combo table                            ← the ceiling
7.7  = 238    combo count (varint)                              ← the "num ca combos from rf" value
```

### 10.3 Decoding field 7.3 (238 × 50 bytes)
`field 7.3` is a fixed array: **238 records of 50 bytes**. Each record is `[2‑byte header]` + up to **6** band‑entries of 8 bytes:
```
<band u16-LE><6 bytes class / CC-count / MIMO>
```
Decoding all 238:
```
distinct bands per combo →  1-band: 48   2-band: 127   3-band: 63   4-band: 0
examples:  B66                         (1 band)
           B41+B39                     (2 band)
           B41+B28+B3                  (3 band)
           B41×3  (0x29 repeated)      (1 band, 3 CC intra-band, class C)
```
The 4th *carrier* is only ever reached via **intra‑band contiguous class C** (`3C+1A`, `B41×3`) — **never** a 4th distinct band. The format has room for 6 band‑entries, so the 3‑band cap is a property of the **data as authored**, not of the record layout.

### 10.4 The concurrency matrix (`field 7.2`)
`field 7.2` is the 56‑entry resource/concurrency bitmask table. Its leaf bit positions are **internal RF resource/band indices** (not 3GPP band numbers), so it can't be trivially mapped to the captured combos, but it is the structure the `ext_config` "band map mask" check consults when deciding whether a candidate combo is realizable. Across variants it differs only in a few entries (v1 vs v2/v3), none of which change the 3‑band outcome.

### 10.5 Variant comparison
```
res.dat field 7.3 (combo table)   v1 == v2 == v3   sha fae6ab71176056a9   (byte-identical)
differences between variants:      cmn.dat calibration; 4/56 entries of field 7.2; field 7.1 length; embedded hash strings
```

## 11. Uplink CA and EN‑DC

### 11.1 Uplink CA — intra‑band only
The advertised capability carries `ca-BandwidthClassUL = C` (2 contiguous UL carriers) on **B1, B3, B7**; `Max UL CC = 2`. Inter‑band UL CA is **off**, and the modem says why: `UL CA not supported hence FGI 113 is disabled` — the FGI bit is *derived* from RF capability, not an independent flag. `lte/ML1/hpue_ulca_enable = 0x01` (on). So UL CA that the hardware supports is already enabled; the rest is the same RF‑table wall as DL, within a single band.

### 11.2 EN‑DC (5G NSA)
The `UE‑MRDC‑Capability` carries ~20 EN‑DC combos; the NR leg is a single carrier (n28 or n78). Notable structure:
- **n28‑anchored** EN‑DC caps at **2 LTE CCs** (3 total, e.g. `1A‑3A_n28A`).
- **n78‑anchored** EN‑DC reaches **3 LTE CCs** (4 total; the 4CC combos all use a 2‑CC carrier in B3 or B7, e.g. `3A‑3A‑7A_n78A`).
- Never more than 3 distinct LTE bands + NR.

The device's observed "3 carriers" at the test site is `B1 + B3 + n28` — exactly the n28 EN‑DC ceiling. Under load it can also camp `B20 + B3 + n78` (n78 at 100 MHz) for materially higher throughput. The practical gap vs. a Samsung flagship is that the latter's table includes 3‑distinct‑LTE‑band + NR combos; this board's does not.

## 12. Provenance — who sets it first

```
physical board 0547 RF front-end          (PA / LNA / antenna-switch / filter routing,
  (what can be tuned simultaneously)         Maxscend/Qorvo/Murata/SmarterMicro parts)
        │  vivo RF team encodes topology
        ▼
RFC device_lut / device_settings           (band → chip/port map, keyed by pid/mid;
                                             e.g. a LUT binds a Maxscend part → mxd8548 tuner on ant 12)
        │  Qualcomm QRCT compiles topology + lab-validated combos
        ▼
res.dat  (field 7.2 concurrency + field 7.3 the 238 combos + field 7.7 count = 238)
        │  packaged into rf_config_0547_v_0.mbn, placed in modem image, SIGNED
        ▼
modem image  →  authenticated by TrustZone (QTEE/PIL) at MPSS boot
        │  RF driver (rflte) inflates res.dat → in-RAM combo table
        ▼
lte_rrc_cap_ca_mgr  →  UE-EUTRA-Capability  →  network
```

"Who sets it first" is therefore the **board's physical RF layout, formalized in the RF card by vivo's RF team and compiled by QRCT** — all at factory/build time, then frozen by the image signature. The 238‑combo / 3‑band table is the last readable fossil of that process. (The RFC *source* and the lab‑validation step are not on the device; only the compiled `device_lut`/`res.dat` are.)

## 13. Can it be changed? (TrustZone / signing)

`res.dat` lives in the **`modem_a`** partition — **not** in a TrustZone partition (`tz_a`, `hyp_a`, `aop_a`, `keymaster_a`, `devcfg_a` are separate). But its integrity is *enforced by* TrustZone. The `rf_config` `.mbn` is a signed Qualcomm image — its ELF carries a **hash/signature segment** (per‑segment SHA + signature + cert chain) alongside the payload.

The two trust domains are distinct:

- **Bootloader unlock disables AVB** for the *Android* chain (boot / vendor_boot / system / vbmeta / dtbo). That is what enables custom ROMs/kernels/root.
- It does **not** disable modem authentication. At MPSS subsystem load, the **PIL loader + QTEE** authenticate the modem image against **QFPROM hardware‑fused root keys**, regardless of bootloader state.

So a modified `res.dat` ⇒ hash mismatch ⇒ TZ rejects the image ⇒ **the modem does not boot at all** (no radio) — not "3→4 CA". Making a change load would require the **OEM/Qualcomm modem signing key**, un‑blowing a one‑way secure‑boot eFuse, or a TZ/PIL exploit — none available or in scope on a retail unit. **The bootloader is the wrong lock.**

Device state confirming the above: `flash.locked=1`, `verifiedbootstate=green`, `vbmeta.device_state=locked`.

## 14. Is the hardware physically incapable? — unproven

**Confirmed:** the ceiling is in the signed RF‑card config (combo table + concurrency matrix, max 3 distinct bands), and the modem enforces it.

**Not confirmed:** that the silicon/antennas are *electrically* incapable of 4 distinct bands. The evidence cuts both ways:
- *Capable:* the X85 modem supports up to 6 DL CCs; sibling RF boards in the same firmware ship 4–5‑distinct‑band tables; this board has ~19 LNAs and 4×4 MIMO.
- *Constrained:* on 0547 the 4th CC only ever comes via intra‑band class C (never a 4th band), consistent with ~3 independently band‑tuned RX paths.

So the 3‑band cap is best described as an **RF‑card configuration / validation decision for this board**, frozen by signature — which may or may not coincide with a hard physical limit. The config bytes alone cannot distinguish the two; confirming true capability would need the board schematic / antenna‑path analysis or modified‑and‑resigned RF data (the signed wall).

## 15. Empirical cross‑device comparison

- At the same site/network, a **Samsung Galaxy S25 Ultra** (SD 8 Elite, X80 modem) reached **4 carriers**; its published capability advertises up to 5CC LTE and 6‑carrier EN‑DC, including 3‑distinct‑LTE‑band + NR combos. Samsung ships a tuned carrier bundle for that market.
- The vivo's own captured capability tops out at 3 distinct bands regardless of provisioning (as proven above).
- The X300 Ultra is **not published** on community CA‑combo databases, consistent with vivo not selling/IOT'ing it in that market.

This is the "capable chip, missing provisioning + conservative board RF card" pattern, seen consistently across three independent signals: firmware (empty market profile), the iPhone/S25U field results, and the RF‑table decode.

## 16. Practical conclusions

1. The 3‑carrier result is the product of **(a)** no per‑PLMN CA MDB entry for that operator (vivo runs no carrier IOT there, unlike Samsung/Apple) **and (b)** board 0547's RF‑card combo table capping at 3 distinct bands.
2. Provisioning *is* consumed at runtime — but combos beyond the RF band‑map are filtered, proven by the modem's own logs.
3. The only non‑invasive lever is to **roam/register on an operator whose provisioned combos fit this board's band‑map**. There is no on‑device setting, EFS edit, or bootloader state that raises the ceiling.
4. The ceiling is sealed by a **hardware root of trust**; removing it is out of reach on a retail unit by design.

## 17. Two investigation threads (credits)

This report consolidates two independent agent sessions on the same device; both converge on the same conclusion.

**Thread A — EFS2 channel, MDB reverse, runtime proof, RF/TZ analysis**
- Built the read‑only EFS2‑over‑diag tooling and the full recursive EFS dump.
- Reverse‑engineered the MDB container (timestamp‑not‑checksum; chunked zlib; PLMN→offset→ASCII combo pool) and built the patched MDB.
- Performed the authorized reversible write and the QShrink F3 capture that proved *provisioning is consumed but RF‑band‑map‑filtered*.
- Decoded `res.dat` field 7.3 / 7.7; traced provenance to the RFC/QRCT build; established the TrustZone/fused‑key signing wall; confirmed BL‑unlock insufficiency.

**Thread B — NV write path, policy‑XML experiments, mechanism discovery**
- Added an on‑device NV write receiver (`cmd‑16`) and probed the ~2 KB write‑size limit.
- Ran `lte_feature_ca.xml` and `carrier_policy.xml` write experiments (written, rebooted, re‑captured), demonstrating those paths are **not** consumed for CA on this firmware — which correctly redirected the search to the MDB.
- From the modem's QShrink strings, identified that base combos come from the RF card and extra per‑PLMN combos are added from `plmn2cacombos_lte.mdb`.
- Located the QMI NAS vendor messages `0xB4` / `0xB5` (`update_ca_band_combo` / `get_ca_band_combo`) as a further, unexercised avenue; made partition backups.

## 18. Tooling

A runnable subset is bundled in [`tools/`](tools/) — see [`tools/README.md`](tools/README.md) for setup and usage. All require root and the on‑device diag socket; **none bypass secure boot**, and the one write‑capable tool is for your **own** device only.

| Tool | Bundled | Purpose |
|---|:---:|---|
| `tools/efs2_tool.py` | ✓ | EFS2 client — `stat`/`get` (read); `put`/`install`/`rm` (write; own device, back up first) |
| `tools/efs2_dump.py` | ✓ | Recursive **read‑only** dump of the entire EFS tree |
| `tools/f3_records.py` | ✓ | Resolve QShrink F3 debug records against a firmware string DB **you supply** |
| `tools/parse_uecap.py` | ✓ | Diff advertised `UE‑EUTRA‑Capability` CA combos from tshark dumps |

Described for completeness but **not bundled** (device/firmware‑specific): a batch EFS reader with retry, a pure‑stdlib A/B OTA `payload.bin` (ZSTD) extractor, a Qualcomm MCFG TLV parser, and an RF front‑end part inventory tool.

---

## Appendix A — EFS2 diag protocol reference

Transport: byte 0 `0x4B` (`DIAG_SUBSYS_CMD_F`), byte 1 `0x13` (`SUBSYS_FS` / EFS2), bytes 2–3 opcode (LE u16), then the opcode payload. Framing: packet + CRC‑16 + `0x7e` delimiter; CRC‑16 poly `0x8408`, init/xor `0xFFFF`; escape `0x7d` (next byte XOR `0x20`). Responses match on the same 4‑byte header; strip it, parse the payload.

Opcodes used: `HELLO=0 OPEN=2 CLOSE=3 READ=4 WRITE=5 READLINK=7 UNLINK=8 OPENDIR=11 READDIR=12 CLOSEDIR=13 STAT=15 SYNC=48 SYNC_STATUS=49`.

| Op | Request payload | Response payload |
|---|---|---|
| HELLO | `6×u32(0x100000) + u32(1,1,1,0xFFFFFFFF)` | ok if `u32@24 == 1` |
| STAT | `path\0` | `result@0, mode@4, size@8` |
| OPEN | `oflag(u32) mode(u32) path\0` (read oflag=0, write=0o1101) | `fd@0, err@4` |
| READ | `fd(u32) nbytes(u32) off(u32)` | `got@8, err@12, data@16…` |
| WRITE | `fd(u32) off(u32) data` | `wrote@8, err@12` |
| CLOSE | `fd(u32)` | — |
| UNLINK | `path\0` | `result@0` |
| READLINK | `path\0` | `err@0, target@4…` |
| OPENDIR | `path\0` | `dirp@0, err@4` |
| READDIR | `dirp(u32) seqno(u32)` | `dirp@0 seqno@4 errno@8 entry_type@12 mode@16 size@20 atime@24 mtime@28 ctime@32 name@36\0` |
| CLOSEDIR | `dirp(u32)` | — |
| SYNC | `seq(u16) "/" \0` | `token@2, err@6` |
| SYNC_STATUS | `seq(u16) token(u32) "/" \0` | status byte (q[2] if len==7 else q[6]); `1`=flushed |

`READDIR` returns one entry per `seqno`; increment from 1 until `errno != 0` or empty name. `mode & 0xF000`: `0x4000`=dir, `0xA000`=symlink, `0x8000`/`0xE000`=regular/item‑file.

## Appendix B — notable non‑CA EFS findings

From the full offline dump (local only; no identifier content reproduced here):

- **China‑origin leftovers (confirms the converted unit):**
  - `SSGCCS/ssgccs_final_config.txt` — a NAS/RRC **null‑encryption** config whose active‑PLMN list is all China MCC‑460 operators (`4G_NAS_NULL_ENC_IN_MCC: 460`). Inert on a non‑460 network.
  - `modem/tdscdma/rrc/special_test_setting_enabled` — TD‑SCDMA is a China‑only 3G standard; dead weight on a global unit.
- **5G voice/mode (writable, network‑gated):** `mmode/nr5g_disable_mode = 0x01` (**SA 5G disabled**, NSA‑only); `mmode/nr5g_full_voice_support = 0x00` (**VoNR disabled**).
- **Uplink power:** `PC2_WHITELIST.xml` enables Power‑Class‑2 (26 dBm) **only for band 41** (not the test market's bands). A regulatory‑sensitive lever; not touched.
- **Confirmed‑normal:** `Thin_UI/enable_thin_ui_cfg = 0x00` (full telephony, not data‑only); IMS services enabled; NR‑DC disabled only in dual‑SIM (no mmWave hardware anyway).
- **Not a lever:** `rfnv/*` (~700 KB, 29 items) is per‑unit factory RF **calibration** (VTNV + zlib), proprietary; no CA content. `lte_feature_disable = 08…10` controls QAM/Rel features, not band count.

## Appendix C — reproduction notes

- Always pin the device: `export ANDROID_SERIAL=<serial>` (an emulator may also be attached).
- Root is temporary KernelSU and **drops on reboot**; re‑enable before diag work. **EFS writes persist across reboot** (modemst), so only write‑time needs root.
- EFS reads return full, untruncated content, unlike the app `cmd‑15` path (capped at 2047 bytes).
- UE‑capability capture: enable the RRC/combo log codes (`0xB0C0` LTE‑RRC‑OTA, `0xB0CD` raw CA combos, `0xB821`/`0xB826` NR), toggle airplane mode to force a `UECapabilityInformation`, stop + pull the qmdl, parse with `scat`/`tshark` or `tools/parse_uecap.py`.
- QShrink F3 resolution needs the firmware's decompressed string database; `tools/qmi_re/offline/f3_records.py` matches hashes and filters to the `lte_rrc_cap_*` / `lte_rrc_mdb` source files.

## Appendix D — glossary

| Term | Meaning |
|---|---|
| **CA** | Carrier Aggregation — combining multiple carriers for more bandwidth |
| **CC** | Component Carrier — one aggregated carrier |
| **EN‑DC** | E‑UTRA‑NR Dual Connectivity — 5G NSA (LTE anchor + NR) |
| **MDB / MRE** | Qualcomm Modem Restriction Engine database (`/mdb/…`) |
| **mcfg_sw** | per‑operator carrier config (MCFG software) |
| **policyman** | modem policy engine for band/RAT/SIM/voice rules |
| **res.dat / cmn.dat** | compiled RF‑card data (resource / common) |
| **RFC** | RF Card — the board's RF topology definition |
| **QRCT** | Qualcomm RF Calibration/Card Tool (builds `res.dat`) |
| **PIL** | Peripheral Image Loader — loads & authenticates subsystem images |
| **QTEE / TZ** | Qualcomm TrustZone Execution Environment |
| **QFPROM** | on‑SoC one‑time‑programmable fuses holding the secure‑boot root |
| **AVB** | Android Verified Boot (what bootloader unlock disables) |
| **FGI** | Feature Group Indicator — per‑feature capability bits in LTE |
| **QShrink** | Qualcomm compressed F3 debug logging (hash + args) |
| **TBCD** | Telephony Binary‑Coded Decimal (PLMN encoding) |

---

## References & disclaimer

- EFS2‑over‑diag protocol follows the open‑source `efstool` in the `s25-ultra-tweaks` KernelSU module (same Qualcomm EFS2 diag subsystem).
- UE‑capability decoding: the HandyMenny `scat` / `uecapabilityparser` ecosystem; community databases cacombos.com and smartphonecombo.it.

**Disclaimer.** This is independent reverse‑engineering of the author's own hardware for educational purposes. It explains *why* a limit exists and demonstrates, with proof, that it is sealed by a hardware root of trust and **cannot** be removed on a retail device. It is not a jailbreak, does not defeat secure boot, and must not be used to exceed regulatory RF limits. All device identifiers are omitted. Vendor, chipset, and tool names are used for identification only; no affiliation or endorsement is implied.
