// Top-level build file — plugin versions are declared here (applied per-module
// with `apply false`) and resolved from gradle/libs.versions.toml.
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.kotlin.android) apply false
    alias(libs.plugins.kotlin.compose) apply false
}
