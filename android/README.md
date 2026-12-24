# Biflok for Android

Native Android client for Biflok, built with Kotlin, Jetpack Compose and Material 3.
Plan and design notes live in `../android-app-plan/`.

## Requirements

- Android 10 or newer (minSdk 29).
- The official WireGuard app for away-from-home access. `https://biflok.example`
  resolves from outside the house only while the WireGuard tunnel is up; the app
  detects that it is unreachable and offers a button to open WireGuard.
- A Biflok account. Sign-in uses the console session cookie, stored encrypted on
  the device with Android Keystore; the password is never stored.

## Install (Obtainium)

Releases are Git tags `android-v<semver>` on `icewall905/biflok` with assets
`biflok-<semver>.apk` and `biflok-<semver>.apk.sha256`.

### Option A — private repository (default)

The repository is private, so Obtainium needs a fine-grained GitHub PAT with
read-only `Contents` access to `icewall905/biflok`.

1. On GitHub: Settings → Developer settings → Fine-grained tokens → Generate new
   token. Repository access: only `icewall905/biflok`. Permissions: Contents =
   Read-only. Copy the token.
2. Install [Obtainium](https://github.com/ImranR98/Obtainium).
3. Add App → URL `https://github.com/icewall905/biflok`.
4. In Obtainium's GitHub source settings for this app:
   - Add the PAT as the GitHub token for the source.
   - Filter release titles/tags by regex: `^android-v`
   - Version extraction regex: `android-v(.+)`
   - APK filter regex: `biflok-.*\.apk$`
5. Install and let Obtainium check for updates. Verify the downloaded APK hash
   against the release's `.sha256` asset if desired.

### Option B — public release-only repository (alternative)

If the owner chooses a public release-only repository
`example/biflok-android-releases`, Obtainium needs no token: add
`https://github.com/example/biflok-android-releases` with the same regexes
above. The release workflow changes to upload there using a `RELEASES_REPO_TOKEN`
secret; this is a deployment-time switch, not the default.

## Develop and debug

Requirements: JDK 21, Android SDK with platform `android-37.0` and build-tools
`36.0.0`. `android/local.properties` (gitignored) must contain the SDK path,
e.g. `sdk.dir=/home/you/Android/Sdk`.

```bash
cd android
./gradlew --console=plain ktlintCheck lintDebug testDebugUnitTest assembleDebug
```

Debug APK: `android/app/build/outputs/apk/debug/app-debug.apk`.

```bash
# Build only the debug APK
./gradlew --console=plain assembleDebug

# Run unit tests
./gradlew --console=plain testDebugUnitTest

# Run instrumented UI tests (needs an emulator, ticket A-90)
./gradlew --console=plain connectedDebugAndroidTest
```

In a public repository, CI `.github/workflows/android-ci.yml` runs on pull requests and pushes touching
`android/**`, runs the same checks and uploads the debug APK artifact. Server CI
is unaffected because of the path filter.

## Release signing (owner only)

Agents must not create or commit a release keystore. The owner creates it and
configures signing material; `android/keystore.properties`, `*.jks` and
`*.keystore` are gitignored.

Local signing with `android/keystore.properties`:

```properties
storeFile=/absolute/path/to/release.jks
storePassword=...
keyAlias=biflok
keyPassword=...
```

`storeFile` is resolved relative to `android/` when not absolute. The Gradle
build in `android/app/build.gradle.kts` also accepts CI environment variables:

| Variable | Meaning |
| --- | --- |
| `BIFLOK_KEYSTORE_BASE64` | base64-encoded keystore file (decoded to a temporary file) |
| `BIFLOK_KEYSTORE_FILE` | path to an already-decoded keystore file (used by the workflow) |
| `BIFLOK_KEYSTORE_PASSWORD` | keystore password |
| `BIFLOK_KEY_ALIAS` | key alias |
| `BIFLOK_KEY_PASSWORD` | key password |

Without signing material `./gradlew assembleRelease` still succeeds but produces
an **unsigned** APK. Partial signing configuration is a build error. Release
builds enable R8 minification and resource shrinking with
`android/app/proguard-rules.pro` keep rules for kotlinx.serialization.

To cut a release: update `VERSION_NAME` in `android/version.properties` and the
matching `## <version>` section in `android/CHANGELOG.md`, merge to `main`, then
on the computer that has the key:

```bash
tools/release_android.sh             # check, build and sign into android/dist
tools/release_android.sh --publish   # the same, then tag and create the GitHub release
```

It uses `android/keystore.properties`, or else the file in `BIFLOK_SIGNING_FILE`
(default `~/.local/share/biflok-android-signing/keystore.properties`). It stops
when the key is not the one the published app was signed with. A fork with its
own key sets `BIFLOK_ANDROID_CERTIFICATE` to that certificate's SHA-256.

`.github/workflows/android-release.yml` does the same on GitHub when started by
hand on an `android-v*` tag. It needs the repository secrets
`BIFLOK_KEYSTORE_BASE64`, `BIFLOK_KEYSTORE_PASSWORD`, `BIFLOK_KEY_ALIAS` and
`BIFLOK_KEY_PASSWORD`.

## Phone assistant

`feature/assist` makes Biflok selectable as Android's digital assistant app (Settings → Phone
assistant opens the system page; Android lets no app ask for the role itself). `AssistActivity`
answers `ACTION_ASSIST` and `VOICE_COMMAND`, opens the chat and leaves a request in
`AssistRequests`, which the chat takes once it is unlocked and on screen. The request stays inside
the process on purpose: a `biflok://` link must not be able to turn the microphone on.

`ChatViewModel.listen` records until `SilenceDetector` hears the person stop, sends the transcript
and plays the reply from `POST /me/speech/speak`. Speech has to be on in the console's settings.
There is no wake word and nothing listens in the background.

```bash
adb shell am start -a android.intent.action.ASSIST -p org.biflok.android
```

## Home screen widgets

`feature/widget` holds the widgets, built with Glance. Each `WidgetKind` has a snapshot that
`WidgetLoader` reads from the console API, `WidgetContent` maps to rows and `WidgetStore` keeps on
the phone; the widgets only ever draw the saved snapshot. `FeedWorker` refreshes the kinds that are
on the home screen at the notification interval, and `WidgetRefresh.request` does so on demand.
A new widget needs a `WidgetKind`, its loader branch, a widget and receiver class, a
`res/xml/widget_*.xml` and a manifest entry.

`WidgetRenderTest` draws every widget; to save the pictures (also the source of the
`drawable-nodpi/widget_preview_*.png` files in the widget picker):

```bash
BIFLOK_WIDGET_RENDERS=/tmp/widgets ./gradlew testDebugUnitTest --tests '*WidgetRenderTest'
```

## Privacy and security

- Widgets keep their last content (mail senders and subjects, events, health numbers) in the app's
  private storage; signing out or an expired session clears it. App lock does not cover widgets;
  "Show details in widgets" in Settings limits them to counts.
- No Firebase, Google Play Services, analytics or crash-reporting SDKs.
- Session cookie encrypted at rest with Android Keystore; never logged. OkHttp
  body logging is off even in debug; cookies are redacted.
- Cleartext HTTP only allowed for the Biflok host (`192.0.2.166`), `localhost`
  and the emulator host (`10.0.2.2`); all other URLs must be HTTPS and the
  sign-in screen rejects other `http://` URLs.
- Remote desktop frames are memory-only, never stored, logged or cached, and the
  phone desktop screen uses `FLAG_SECURE`.
- Android backup is disabled (`allowBackup="false"`, extraction rules exclude
  everything).
- Desktop remote control is opt-in on the PC per session, same-person only, PC
  STOP always wins, and the PC overlay shows when the phone is attached/driving.
