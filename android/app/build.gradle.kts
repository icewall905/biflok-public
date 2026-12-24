import java.io.File
import java.util.Base64
import java.util.Properties

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.ksp)
    alias(libs.plugins.ktlint)
}

val versionProperties =
    Properties().apply {
        rootProject.file("version.properties").inputStream().use { load(it) }
    }
val appVersionName =
    versionProperties.getProperty("VERSION_NAME")?.trim()
        ?: error("VERSION_NAME is missing from android/version.properties")
val versionMatch =
    Regex("""^(\d+)\.(\d+)\.(\d+)$""").matchEntire(appVersionName)
        ?: error("VERSION_NAME must be semver (major.minor.patch), got '$appVersionName'")
val appVersionCode =
    versionMatch.groupValues[1].toInt() * 10_000 +
        versionMatch.groupValues[2].toInt() * 100 +
        versionMatch.groupValues[3].toInt()

// Release signing: android/keystore.properties locally (storeFile, storePassword, keyAlias,
// keyPassword) or CI env vars (BIFLOK_KEYSTORE_FILE or BIFLOK_KEYSTORE_BASE64,
// BIFLOK_KEYSTORE_PASSWORD, BIFLOK_KEY_ALIAS, BIFLOK_KEY_PASSWORD). Missing material falls back
// to an unsigned release build; CI fails loudly before publishing.
val keystorePropertiesFile = rootProject.file("keystore.properties")
val keystoreProperties =
    Properties().apply {
        if (keystorePropertiesFile.isFile) {
            keystorePropertiesFile.inputStream().use { load(it) }
        }
    }

fun signingProperty(name: String): String? = keystoreProperties.getProperty(name)?.trim()?.takeIf { it.isNotEmpty() }

fun signingEnv(name: String): String? = System.getenv(name)?.trim()?.takeIf { it.isNotEmpty() }

val releaseStoreFileValue = signingProperty("storeFile") ?: signingEnv("BIFLOK_KEYSTORE_FILE")
val releaseStoreBase64 = signingEnv("BIFLOK_KEYSTORE_BASE64")
val releaseStorePassword = signingProperty("storePassword") ?: signingEnv("BIFLOK_KEYSTORE_PASSWORD")
val releaseKeyAlias = signingProperty("keyAlias") ?: signingEnv("BIFLOK_KEY_ALIAS")
val releaseKeyPassword = signingProperty("keyPassword") ?: signingEnv("BIFLOK_KEY_PASSWORD")

val releaseKeystoreFile: File? =
    when {
        releaseStoreFileValue != null -> rootProject.file(releaseStoreFileValue)
        releaseStoreBase64 != null -> {
            val decoded =
                layout.buildDirectory
                    .file("signing/release-keystore.jks")
                    .get()
                    .asFile
            decoded.parentFile.mkdirs()
            decoded.writeBytes(Base64.getMimeDecoder().decode(releaseStoreBase64))
            decoded.deleteOnExit()
            decoded
        }
        else -> null
    }

val hasSigningInput =
    releaseStoreFileValue != null ||
        releaseStoreBase64 != null ||
        releaseStorePassword != null ||
        releaseKeyAlias != null ||
        releaseKeyPassword != null
val releaseSigningConfigured =
    releaseKeystoreFile != null &&
        releaseKeystoreFile.isFile &&
        releaseStorePassword != null &&
        releaseKeyAlias != null &&
        releaseKeyPassword != null

if (hasSigningInput && !releaseSigningConfigured) {
    error(
        "Incomplete release signing configuration: provide storeFile (readable keystore), " +
            "storePassword, keyAlias and keyPassword in android/keystore.properties, or " +
            "BIFLOK_KEYSTORE_FILE (or BIFLOK_KEYSTORE_BASE64), BIFLOK_KEYSTORE_PASSWORD, " +
            "BIFLOK_KEY_ALIAS and BIFLOK_KEY_PASSWORD in the environment.",
    )
}

android {
    namespace = "org.biflok.android"
    compileSdk = 37

    defaultConfig {
        applicationId = "org.biflok.android"
        minSdk = 29
        targetSdk = 37
        versionCode = appVersionCode
        versionName = appVersionName
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"
    }

    signingConfigs {
        if (releaseSigningConfigured) {
            create("release") {
                storeFile = requireNotNull(releaseKeystoreFile)
                storePassword = requireNotNull(releaseStorePassword)
                keyAlias = requireNotNull(releaseKeyAlias)
                keyPassword = requireNotNull(releaseKeyPassword)
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
            signingConfig = signingConfigs.findByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }

    sourceSets {
        // The remote-protocol fixtures are the contract shared with the server and Desktop Bee;
        // tests read them from the repository instead of a copy (remote/{phone,server}/<type>.json).
        getByName("test") {
            resources.srcDir("../../desktop/protocol-fixtures")
        }
        getByName("androidTest") {
            assets.srcDir("../../desktop/protocol-fixtures")
        }
    }

    testOptions {
        unitTests {
            isIncludeAndroidResources = true
            all { test ->
                // CI shows why a test failed, not just where.
                test.testLogging {
                    events("failed")
                    exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
                    showStandardStreams = false
                }
            }
        }
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.android)
    implementation(libs.androidx.datastore.preferences)
    implementation(libs.okhttp)
    implementation(libs.okhttp.sse)
    implementation(libs.okhttp.logging.interceptor)
    implementation(libs.retrofit)
    implementation(libs.retrofit.kotlinx.serialization)
    implementation(libs.tink.android)
    implementation(libs.androidx.navigation.compose)
    implementation(libs.androidx.glance.appwidget)
    implementation(libs.androidx.biometric)
    implementation(libs.coil.compose)
    implementation(libs.coil.network.okhttp)
    implementation(libs.markdown.renderer.m3)
    implementation(libs.androidx.room.runtime)
    implementation(libs.androidx.room.ktx)
    implementation(libs.androidx.work.runtime.ktx)
    implementation(libs.androidx.core.splashscreen)
    implementation(libs.aboutlibraries.compose.m3)
    implementation(libs.osmdroid.android)
    ksp(libs.androidx.room.compiler)

    implementation(platform(libs.compose.bom))
    implementation(libs.compose.ui)
    implementation(libs.compose.ui.graphics)
    implementation(libs.compose.ui.tooling.preview)
    implementation(libs.compose.material3)
    implementation(libs.compose.material.icons.extended)

    debugImplementation(libs.compose.ui.tooling)
    debugImplementation(libs.compose.ui.test.manifest)

    testImplementation(platform(libs.compose.bom))
    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.okhttp.mockwebserver)
    testImplementation(libs.turbine)
    testImplementation(libs.robolectric)
    testImplementation(libs.compose.ui.test.junit4)
    testImplementation(libs.androidx.test.core)
    testImplementation(libs.androidx.test.ext.junit)

    // A-90 smoke tests (see the androidTest configuration note below).
    androidTestImplementation(platform(libs.compose.bom))
    androidTestImplementation(libs.compose.ui.test.junit4)
    androidTestImplementation(libs.androidx.test.core)
    androidTestImplementation(libs.androidx.test.ext.junit)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.okhttp.mockwebserver)
}

// The app runtime pins androidx.concurrent 1.1.0 strictly for the test APK while androidx.test
// asks for 1.2.0; the test APK uses the app's copy, which is already in the app APK.
configurations
    .matching { it.name.contains("AndroidTest") }
    .configureEach { exclude(group = "androidx.concurrent") }
