import java.util.Base64

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// Keep the Flutter command line for Android builds. Android opens the site directly.
val siteHost = providers.gradleProperty("dart-defines").orNull.orEmpty()
    .split(",").map { String(Base64.getDecoder().decode(it)) }
    .lastOrNull { it.startsWith("SOLVETRAIL_HOST=") }?.substringAfter("=")
    ?.lowercase() ?: "train.xingchen7749.xyz"
require(siteHost.length <= 253 && siteHost.split('.').all {
    it.matches(Regex("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"))
}) { "SOLVETRAIL_HOST must be a domain name without scheme, path or port" }

android {
    packaging.jniLibs.excludes.addAll(listOf("**/libflutter.so", "**/libapp.so", "**/libVkLayer_khronos_validation.so"))
    buildFeatures { buildConfig = true }
    namespace = "xyz.xingchen7749.solvetrail"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        applicationId = "xyz.xingchen7749.solvetrail"
        buildConfigField("String", "SITE_HOST", "\"$siteHost\"")
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        // Android releases can advance independently of the website.
        versionCode = 4
        versionName = "2026.12.27"
    }

}

// The Android launcher needs only the native assets. Keep the standard Flutter APK
// output step, without copying the Dart kernel and fonts into the APK.
afterEvaluate {
    tasks.withType<com.flutter.gradle.tasks.CopyFlutterAssetsTask>().configureEach {
        intermediateDir.set(mergedAssetsDir)
    }
}

dependencies {
    implementation("androidx.activity:activity:1.8.1")
    implementation("androidx.swiperefreshlayout:swiperefreshlayout:1.1.0")
    testImplementation("junit:junit:4.13.2")
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
