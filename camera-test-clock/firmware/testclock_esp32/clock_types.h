// types of testclock_esp32.ino (a header, so Arduino's generated prototypes see them)
#pragma once
#include <Arduino.h>
#include "driver/spi_master.h"

enum Kind : uint8_t { K_GAP, K_REF, K_FIX, K_JOHN, K_GDAY, K_GS, K_GM, K_GH, K_SEP };   // SEP: H:M:S colon, always on
struct Slot { Kind kind; uint8_t a; uint8_t b; uint8_t group; };  // JOHN: a decade, b led; Gray: a bit

#define MAX_SLOTS 64
struct Strip {
  const char *name;
  Slot slot[MAX_SLOTS];
  int n = 0;
  uint8_t on[MAX_SLOTS];
  uint8_t col[MAX_SLOTS];                // colour bits per LED (COL_R | COL_G | COL_B), each lit at 255
  uint8_t *buf[2] = {nullptr, nullptr};  // DMA buffers: start frame, LED frames, end zeros
  int bytes = 0;
  spi_device_handle_t dev = nullptr;
  spi_transaction_t tr[2];
};

enum Mode : uint8_t { M_RUN, M_ALL_ON, M_ALL_OFF };

struct Model { int64_t base_local; int64_t base_utc; double rate; uint32_t gen; bool fix; bool gps; };

struct Stats { int64_t late_max; uint32_t late_over; uint32_t steps; uint32_t resync;
               int64_t setup_min; int64_t setup_max; int64_t late_at; };

// utc_us = base_utc + (local_us - base_local) * rate; gen changes on a jump (face task resyncs)
