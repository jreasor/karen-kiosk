#!/system/bin/sh
LOG=/data/local/tmp/karen-boot.log
exec >"$LOG" 2>&1
echo "START $(date)"
i=0
while [ "$i" -lt 60 ]; do
  if [ "$(getprop sys.boot_completed)" = "1" ]; then
    break
  fi
  i=$((i + 1))
  sleep 2
done
sleep 1
am start -W --user 0 -n com.valis.karenkiosk/.MainActivity
RC=$?
if [ "$RC" != "0" ]; then
  sleep 3
  am start -W --user 0 -n com.valis.karenkiosk/.MainActivity
  RC=$?
fi
echo "RC=$RC"
echo 0 > /sys/class/sec/sec_touchkey/touchkey_brightness_level 2>/dev/null || true
