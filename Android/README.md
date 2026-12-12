# Android monitor

Build the test client with JDK 17, Android SDK 35 and Gradle 8.9 using `gradle -p Android assembleDebug` from the repository root.

Connect the phone to the same private Tailscale network as your monitor. Enter the full machine DNS name without a scheme, port or path. Enter the 16-character session code locally. The app keeps the code in memory and stores only the DNS name. Never paste the code into issues or logs.

Check that sample times change over mobile data. Test disconnection by stopping the monitor. Alerts require the app to stay in the foreground and notification permission to be granted. A thermal zone reading is distinct from a CPU package reading. This app has no remote control commands.

Debug builds are for testing only. Separate build runs can produce different signing keys.
