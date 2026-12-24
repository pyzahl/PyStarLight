// Copy to secrets.h (git-ignored, never committed) and fill in. Without secrets.h the clock starts
// without WiFi: set it with U <unix> over serial, or wait for GPS.
#pragma once
#define WIFI_SSID   "your-network"
#define WIFI_PASS   "your-password"
// (HOME_SSID / HOME_PASS are taken too)
// #define NTP_SERVER  "pool.ntp.org"   // optional: e.g. your router or a local NTP server
