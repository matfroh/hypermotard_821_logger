[app]

title = Ducati Hypermotard 821 Dashboard and logger
package.name = hyper821app
package.domain = org.example

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,json
source.exclude_dirs = .buildozer,bin,__pycache__

version = 0.1.2

# Pin versions so p4a doesn't pick a mismatching combination.
# Add any other libs you import (e.g. pyjnius, plyer, android) here.
requirements = python3==3.11.5,hostpython3==3.11.5,kivy==2.3.1,pyjnius,android

orientation = all
fullscreen = 0

# BLUETOOTH_CONNECT / BLUETOOTH_SCAN are required on Android 12+ (API 31+)
android.permissions = INTERNET,ACCESS_NETWORK_STATE,ACCESS_FINE_LOCATION,ACCESS_COARSE_LOCATION,BLUETOOTH,BLUETOOTH_ADMIN,BLUETOOTH_CONNECT,BLUETOOTH_SCAN

android.api = 34
android.minapi = 24
android.ndk = 25b
android.ndk_api = 24
android.archs = arm64-v8a
android.release_artifact = apk

android.accept_sdk_license = True
android.enable_androidx = True

[buildozer]
log_level = 2
warn_on_root = 1
