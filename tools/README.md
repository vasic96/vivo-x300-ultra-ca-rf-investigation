# Tools

A small, self‑contained toolkit for reading (and, with explicit intent, writing) Qualcomm
modem **EFS** over the on‑device **diag** socket, plus decoders for UE‑capability and
QShrink F3 logs. These are the tools used in the [main report](../README.md).

> **For your own device only.** These talk to the modem that your SIM is registered on.
> They require **root**, do **not** bypass secure boot, and do **not** (and cannot) change
> the signed RF combo table — see the main report for why. Modem EFS holds subscriber
> identifiers; keep anything you pull **local**.

## Requirements

- `adb` on the host; a device with **root** (e.g. KernelSU/Magisk) exposing `/vendor/bin/diag_socket_log`.
- `python3` (standard library only).
- If more than one device/emulator is attached: `export ANDROID_SERIAL=<your-serial>`.

## How the transport works

Modem EFS is encrypted at rest, so it's read/written **through the modem** over the EFS2
diag subsystem. There's usually no USB diag on retail builds, so the path is the on‑device
`diag_socket_log` bridge (diag ⇄ TCP), reached from the host via `adb reverse`:

```
host (python EFS2 client, TCP server)  ⇄  adb reverse  ⇄  phone: diag_socket_log  ⇄  modem EFS2
```

`efs2_tool.py` and `efs2_dump.py` do this orchestration for you. The one rule to remember:

> **Only one `diag_socket_log` can own the diag‑router.** A leftover/backgrounded bridge
> makes every new connection's `HELLO` fail. Always clear it first with
> `adb shell /vendor/bin/diag_socket_log -k`, and never background the bridge.

`efs2_dump.py` runs `-k` automatically; for manual `efs2_tool.py` runs, do it yourself.

## Tools

### `efs2_tool.py` — EFS2 client (read + write)

Single‑operation EFS2 client (server mode: it listens, the phone bridge connects to it).

```bash
PORT=2505
adb shell /vendor/bin/diag_socket_log -k                 # clear any stale bridge
adb reverse tcp:$PORT tcp:$PORT
# in another shell, start the client, then start the bridge:
python3 tools/efs2_tool.py 127.0.0.1 $PORT stat /policyman/device_config.xml
adb shell /vendor/bin/diag_socket_log -a 127.0.0.1 -p $PORT -r 3
# cleanup:
adb shell /vendor/bin/diag_socket_log -k ; adb reverse --remove tcp:$PORT
```

Commands: `stat <efs>` · `get <efs> <local>` · `install <local> <efs>` (write + readback‑verify) ·
`put <local> <efs>` · `rm <efs>` · `wtest <scratch_efs>` (write→readback→unlink self‑test).

> ⚠️ **Write commands (`put`/`install`/`rm`) modify modem EFS.** Use only on your own
> device, with a reason, after `get`‑ing a backup of the original. A write replaces the
> whole file; `install` reads it back and reports `PASS`/`FAIL`; `sync` flushes to flash.
> Never touch signed/read‑only firmware paths. Writing a malformed file can disrupt
> service (reversible by writing the original back).

### `efs2_dump.py` — recursive **read‑only** EFS dump

Walks the entire EFS from `/` (`OPENDIR/READDIR/CLOSEDIR`), pulls every file, records
symlinks, and mirrors to `<outdir>/tree/` with an `INDEX.tsv` (path · type · mode · size ·
sha256). Resumable; self‑orchestrates the bridge. No write commands are ever sent.

```bash
python3 tools/efs2_dump.py --outdir ./efs_dump --port 2505
```

### `f3_records.py` — resolve QShrink (F3) debug records

Modem debug logs are emitted in Qualcomm's QShrink form (a hash + packed args, format
strings stripped to a separate DB). This matches the hashes in a `.qmdl` capture against a
string DB and prints readable, file‑and‑line‑tagged records (filtered to the CA/RF/MDB
source files).

```bash
python3 tools/f3_records.py <qdb_strings.txt> report.txt capture.qmdl [more.qmdl ...]
```

> You must **supply `qdb_strings.txt` yourself** — it is the QShrink hash→`file:line:format`
> table extracted from *your own* device's modem firmware. It is firmware‑derived and is
> **not** included here. Expected line format: `hash:...:...:...:source_file.c:format`
> (decimal `hash` > 0xffff in field 0, source file in field 4, format in field 5).

### `parse_uecap.py` — summarise / diff advertised CA combos

Reads a `tshark -V` text dump of a `UECapabilityInformation` and prints the per‑combo
distinct‑band histogram + examples; with two files, diffs them (e.g. before/after a write,
or device‑vs‑device).

```bash
scat -t qc -d capture.qmdl -F out.pcap
tshark -r out.pcap -V -Y lte-rrc.ueCapabilityInformation > capA.txt
python3 tools/parse_uecap.py capA.txt [capB.txt]
```

## Capturing a `.qmdl` (for `f3_records.py` / `parse_uecap.py`)

Enable the relevant diag log codes (`0xB0C0` LTE‑RRC‑OTA, `0xB0CD` raw CA combos,
`0xB821`/`0xB826` NR), run `diag_mdlog` (or your capture tool of choice), toggle airplane
mode to force a fresh `UECapabilityInformation`, then stop and pull the `.qmdl`. Decode with
the HandyMenny `scat` fork / `uecapabilityparser` ecosystem.

## Protocol reference

The full EFS2 opcode/wire‑format table is in the main report, **Appendix A**. The EFS2
protocol here is a clean reimplementation of the approach in the open‑source `efstool`
(the `s25-ultra-tweaks` KernelSU module).
