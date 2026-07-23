plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
}

android {
    namespace = "com.aipet.wear"
    compileSdk = 35

    defaultConfig {
        applicationId = "com.aipet.wear"
        // minSdk 30 = Wear OS 3+, covers the Pixel Watch line (Pixel Watch 3
        // ships Wear OS 5.1 / API 35).
        minSdk = 30
        targetSdk = 35
        versionCode = 1
        versionName = "0.1.0"
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions {
        jvmTarget = "17"
    }

    buildFeatures {
        compose = true
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.tooling.preview)
    // OPE-223: animateDpAsState/animateFloatAsState for the face-grows-on-
    // touch and connection-status-dims transitions. Version comes from the
    // compose-bom platform() import above, same as the other compose.*
    // artifacts.
    implementation(libs.androidx.compose.animation)
    debugImplementation(libs.androidx.compose.ui.tooling)

    // Wear OS-specific Compose (Material 3 for Wear + Foundation, NOT the
    // phone/tablet androidx.compose.material3 library).
    implementation(libs.androidx.wear.compose.material3)
    implementation(libs.androidx.wear.compose.foundation)
    implementation(libs.androidx.wear.tooling.preview)

    // Will be needed starting OPE-195/196 (mic capture + WebSocket client);
    // included now so the scaffold doesn't need a second dependency pass.
    implementation(libs.kotlinx.coroutines.android)

    // OPE-196: WebSocket client streaming audio to the Mac server.
    implementation(libs.squareup.okhttp)
}
