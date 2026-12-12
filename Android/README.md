# CoreBook Watch

Separate test app. Connect over Tailscale, allow notifications and wait for LIVE. Choose Remember to encrypt pairing details on this device using Android Keystore and request a periodic network job. Forget removes the saved pairing and cancels checks. Reconnecting manually also clears the previous schedule.

Foreground checks run every five seconds. Background checks request a 15-minute interval. Android may defer them for battery, idle or network reasons. No external push service. Reopen after force stop. A PC code change requires pairing again.

Build with Gradle 8.9, JDK 17 and Android SDK 35. Debug certificates change between builds.
