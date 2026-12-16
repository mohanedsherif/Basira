# BASIRA — Mobile OCR Rollback Guide

> **Superseded (2026-12-14):** the native on-device OCR described here (ML Kit / Apple Vision) was replaced by
> cloud reading through the phone. See `CLOUD_OCR_ARCHITECTURE.md`, `CLOUD_OCR_DEPLOYMENT_GUIDE.md` and
> `CLOUD_OCR_TEST_RESULTS.md`. Kept for the record; the job system it describes is still the base.

The mobile OCR path is switched by configuration, and the code keeps EasyOCR intact. You can
therefore roll back at three levels, cheapest first. None of them touches `~/basira/data`
(faces, SOS database) or the venv.

## Level 1 — Back to EasyOCR on the glasses (seconds, no reinstall)

The release default is already `pi_easyocr`. If you switched to the phone in `~/basira/.env`:

```bash
# On the Pi
sed -i 's/^BASIRA_OCR_PROVIDER=.*/BASIRA_OCR_PROVIDER=pi_easyocr/' ~/basira/.env
grep ^BASIRA_OCR ~/basira/.env
sudo systemctl restart basira
journalctl -u basira -n 30 --no-pager | grep -i -E "ocr|startup|error"
```

Behaviour is then exactly the deployed Full edition's: EasyOCR reads on the Pi. The only change
is that each reading is also recorded as a job, so the app can show it.

## Level 2 — Reading off entirely

```bash
echo 'BASIRA_OCR_ENABLED=false' >> ~/basira/.env && sudo systemctl restart basira
```

"Read text" then answers "Text reading is disabled", as the Core edition always did.

## Level 3 — Previous release (the verified Full edition, `4020304`)

`install_release.sh` moves every replaced release into `~/basira/backups/<stamp>/` before it
activates a new one, so the verified build can be put back:

```bash
# On the Pi
bash ~/basira/release-tool.sh --list-backups
bash ~/basira/release-tool.sh --rollback <stamp-of-the-4020304-install>
bash ~/basira/release-tool.sh --start          # starts the service; rolls back again if unhealthy
bash ~/basira/app/scripts/deploy/verify_pi.sh --edition full
```

Expect the earlier baseline (24 checks passed, 0 failed, 2 expected skips). The verify script
on `basira-mobile-ocr` adds one check ("Text-reading settings are valid"), so a new release
reports 25 checks.

## Phone

* Expo Go keeps working with the same app: it has no native OCR module, so the panel says that a
  development build is needed and the phone simply does not volunteer as a reader. Nothing else
  changes.
* To stop the phone reading without uninstalling it: **Reading settings → Read on this phone →
  off**, or close the app (the glasses then answer "needs the Basira app open").
* To remove the development build: uninstall it (`adb uninstall org.basira.glasses`) and use
  Expo Go again.

## Code

The work lives on branch `basira-mobile-ocr` in its own worktree. The core OCR job manager and
its integration were committed by the user on `basira-phase1-safety-fixes` in `5dea87e` and
`7022fab`, together with unrelated files. To build a release without any of this, build from
`4020304` (`git worktree add ../basira-4020304 4020304`), not by reverting commits on a shared
branch.
