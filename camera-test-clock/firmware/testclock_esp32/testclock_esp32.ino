// camera-test-clock: GPS LED reference clock for camera timing (first sketch, 2026-12-18)
//
// Two APA102 / SK9822 strips, each on its own hardware SPI port (see camera-test-clock/memory.md):
//   FAST strip (VSPI), 22 LEDs: Johnson decades 0.1 ms, 1 ms, 10 ms, 100 ms (5 LEDs each, fastest first
//                      at the data input), a dark gap, REF (always on) at the far end.
//   SLOW strip (HSPI), 22 LEDs: time of day in cyclic Gray code, seconds 6, minutes 6, hours 6 bits
//                      (LSB first, seconds at the data input; or one 17-bit Gray of the second of the
//                      day), a colon LED (SEP, magenta, on .0-.5 s) between the fields, then ON (REF) and FIX (GPS fix +
//                      PPS lock): both on with a fix, without one they alternate (ON .0-.5 s, FIX .5-1 s). LEDs left over on a strip (FAST_LEDS / SLOW_LEDS) are sent dark.
// All LEDs are only fully on or off (one colour channel at 255, no PWM levels).
//
// Time: demo mode (no GPS): free running on the ESP32 crystal, set over USB serial (115200 baud):
//   T hh:mm:ss[.ffffff]   time of day (UTC)       D yyyy-mm-dd   date
//   U <unix seconds>[.f]  date + time at once, e.g. from a host one-liner
//   A all on   O all off   R run (clock face)   G <0..31> global brightness
//   L layout   X self test   ? help
// With a GPS (u-blox, PPS on PPS_PIN, NMEA RMC on UART2): every PPS + its RMC re-anchors the clock,
// the crystal rate is measured from successive PPS, FIX lights while locked. Not tested yet (no GPS).
//
// Core 1 runs only the face task: busy-waits on esp_timer (1 us) until the next 0.1 ms step minus
// LEAD_US, then starts both SPI transfers (DMA). Serial, GPS and the PPS interrupt run on core 0.
// The slow strip starts ~10 us after the fast one (the second driver call): a fixed delay.
// LED i of a strip switches about (32 + 32 i) / SPI_HZ after its transfer starts (APA102: as the data
// passes; SK9822: check, it may latch at the following zero frame). The decoder subtracts these delays.
//
// Power: one channel at 255 with global 31 is ~20 mA per lit LED (global 6: ~4 mA); 44 LEDs, half lit: < 0.5 A.
// Feed the strips from 5 V, common ground with the ESP32; 3.3 V data/clock usually works on short leads.

#include <Arduino.h>
#include "driver/spi_master.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "clock_types.h"
#include "soc/gpio_reg.h"
#if __has_include("secrets.h")
#include "secrets.h"                                 // WIFI_SSID, WIFI_PASS [, NTP_SERVER]: git-ignored
#endif
#if !defined(WIFI_SSID) && defined(HOME_SSID)        // the owner's other projects name them HOME_*
#define WIFI_SSID HOME_SSID
#define WIFI_PASS HOME_PASS
#endif
#ifdef WIFI_SSID
#include <WiFi.h>
#include "esp_sntp.h"
#include "esp_wifi.h"
#ifndef NTP_SERVER
#define NTP_SERVER "pool.ntp.org"
#endif
#endif

/* =====================================================================================

Strip	ESP32 SPI	CLK (CI)	DATA (DI)
Fast: four Johnson decades (0.1 / 1 / 10 / 100 ms)	VSPI (SPI3_HOST)	GPIO 18	GPIO 23
Slow: ON, hours, minutes, seconds (Gray),       FIX	HSPI (SPI2_HOST)	GPIO 14	GPIO 13

The other pins in the firmware:

GPIO 4: GPS PPS input.
GPIO 16 / 17: GPS UART2 (RX / TX).
GPIO 2: marker output, high from each full second to the half second. Use it for scope checks.
Wiring notes for SK9822 strips:

Input end: connect to the end marked DI / CI, where the arrows on the tape point away.
Power: run the strips from their own 5 V supply. Connect that supply's GND to the ESP32's GND.
Level shifter: the ESP32 drives 3.3 V into 5 V LED inputs, and the firmware sends data at 20 MHz.
Short wires often work without help, but a 74AHCT125 or 74HCT245 makes the signal reliable.\
If LEDs flicker or show the wrong pattern without a shifter, lower SPI_HZ. At 2 MHz,
one 20-LED frame still takes only about 0.4 ms. That is longer than the 100 µs step, though,
so the timing would have to be checked again.
SK9822 vs APA102: the firmware's end frame
(4 zero bytes plus extra zero bytes for the strip length)
is enough for the SK9822, so no change should be needed. 
The SK9822 handles the 5-bit brightness value differently
(it sets the LED current rather than dimming by fast switching).
That only changes how bright the LEDs look, not the timing.

====================================================================================== */

// ---------------- configuration ----------------
#define SPI_HZ          20000000   // strip clock
#define GLOBAL_DEFAULT  1          // 2/31 (1 = the lowest that lights, 0 = off). SK9822: global = LED current,
                                   // no PWM: dim here.
                                   // A real APA102: its global is a slow PWM: use 31 and dim by filter
// colours: channel bits, each lit channel fully at 255 (no PWM levels, so no flicker):
// COL_R 4, COL_G 2, COL_B 1; mixes: 6 yellow, 3 cyan, 5 magenta, 7 white. Live: serial C (help: ?)
#define COL_B 1
#define COL_G 2
#define COL_R 4
#define FAST_COLORS     {COL_G, COL_G, COL_G, COL_G}   // per fast decade: 0.1 ms, 1 ms, 10 ms, 100 ms
#define FAST_REF_COLOR  (COL_R | COL_B)   // fast strip REF: magenta (special LEDs in mixes, data in pure colours)
#define SEC_COLOR       COL_R      // Gray seconds (also the 17-bit day Gray, SLOW_DAY_GRAY)
#define MIN_COLOR       COL_G      // Gray minutes
#define HOUR_COLOR      COL_B      // Gray hours
#define SLOW_REF_COLOR  (COL_R | COL_B)   // slow strip ON (REF): magenta, as the fast REF
#define FIX_COLOR       (COL_R | COL_G)   // GPS fix + PPS lock: yellow
#define SEP_COLOR       (COL_R | COL_B)   // the colons between hours, minutes, seconds: magenta
#define FAST_SCLK       18         // VSPI IOMUX pins
#define FAST_MOSI       23
#define SLOW_SCLK       14         // HSPI IOMUX pins
#define SLOW_MOSI       13
#define PPS_PIN         4
#define GPS_RX          16
#define GPS_TX          17
#define GPS_BAUD        9600
#define FAST_LEDS       22         // LEDs on the fast strip (layout padded with dark LEDs to this)
#define SLOW_LEDS       22         // LEDs on the slow strip
#define FAST_GAP        0          // dark LEDs between the fast decades (3 gaps)
#define SLOW_SEP        1          // 1: a colon LED between the slow Gray fields (S : M : H), 0: dark gap
#define SEP_BLINK       1          // 1: colons on from each full second to the half second (as MARK_PIN),
                                   //    the slow strip then also written at .5 s; 0: always on
#define FAST_DECADES    4          // 0.1 ms, 1 ms, 10 ms, 100 ms
#define SLOW_DAY_GRAY   0          // 1: 17-bit Gray of the second of the day; 0: S, M, H fields, 6 bits each
#define FAST_REF        1          // 1: dark gap + REF LED at the fast strip's far end (LEDs 21, 22)
#define STEP_US         100        // fastest decade's step
#define LEAD_US         12         // start this early: spi_device_polling_start takes 9-10 us (measured),
                                   // + first decade's LED delay; calibrate on a scope / photodiode
#define MARK_PIN        2          // high from each full second to the half second (on-board LED on most
                                   // WROOM boards; scope trigger: rises at the trigger moment); -1: off
#define CAL_PIN         33         // calibration switch to GND (internal pull-up; open = off): all LEDs
                                   // on during the calibration window each minute; -1: no switch
#define CAL_START_S     1          // calibration window: seconds CAL_START_S .. + CAL_LEN_S of each minute
#define CAL_LEN_S       2          // (the decoder takes each LED's full level from frames fully inside it:
                                   // 2 s fit any exposure up to 1 s at any phase)
// ------------------------------------------------

static const int64_t DAY_US = 86400LL * 1000000LL;
static const int64_t POW10[] = {1, 10, 100, 1000, 10000, 100000, 1000000};

// ---------------- face layout ----------------

static Strip fast, slow;

static void add(Strip &s, Kind k, uint8_t a = 0, uint8_t b = 0, uint8_t g = 0) {
  if (s.n < MAX_SLOTS) s.slot[s.n++] = Slot{k, a, b, g};
}
static void gap(Strip &s, int n) { for (int i = 0; i < n; i++) add(s, K_GAP, 0, 0, 255); }
static void pad(Strip &s, int leds) {
  if (s.n > leds) Serial.printf("WARNING: %s layout has %d LEDs, the strip %d\n", s.name, s.n, leds);
  while (s.n < leds) add(s, K_GAP, 0, 0, 255);
}

static uint8_t fast_colors[] = FAST_COLORS;
static uint8_t fast_ref_color = FAST_REF_COLOR, sec_color = SEC_COLOR, min_color = MIN_COLOR,
               hour_color = HOUR_COLOR, slow_ref_color = SLOW_REF_COLOR, fix_color = FIX_COLOR,
               sep_color = SEP_COLOR;

static void apply_colors() {                         // slot colours from the settings (byte writes)
  for (int i = 0; i < fast.n; i++) {
    const Slot &q = fast.slot[i];
    fast.col[i] = q.kind == K_JOHN ? fast_colors[q.a % (sizeof(fast_colors))] : fast_ref_color;
  }
  for (int i = 0; i < slow.n; i++) {
    const Slot &q = slow.slot[i];
    slow.col[i] = q.kind == K_REF ? slow_ref_color : q.kind == K_FIX ? fix_color : q.kind == K_SEP ? sep_color
                : q.kind == K_GM ? min_color : q.kind == K_GH ? hour_color : sec_color;
  }
}

static void build_layout() {
  fast.name = "fast";
  for (int d = 0; d < FAST_DECADES; d++) {
    for (int i = 0; i < 5; i++) add(fast, K_JOHN, d, i, d);
    if (d < FAST_DECADES - 1) gap(fast, FAST_GAP);
  }
#if FAST_REF
  gap(fast, 1);
  add(fast, K_REF, 0, 0, 254);
#endif
  pad(fast, FAST_LEDS);
  slow.name = "slow";
#if SLOW_DAY_GRAY
  for (int b = 0; b < 17; b++) add(slow, K_GDAY, b, 0, 0);
#else
  for (int b = 0; b < 6; b++) add(slow, K_GS, b, 0, 0);
  if (SLOW_SEP) add(slow, K_SEP, 0, 0, 252); else gap(slow, 1);
  for (int b = 0; b < 6; b++) add(slow, K_GM, b, 0, 1);
  if (SLOW_SEP) add(slow, K_SEP, 0, 0, 252); else gap(slow, 1);
  for (int b = 0; b < 6; b++) add(slow, K_GH, b, 0, 2);
#endif
  add(slow, K_REF, 1, 0, 254);                       // a = 1: the slow ON, alternates with FIX without a fix
  add(slow, K_FIX, 0, 0, 253);
  pad(slow, SLOW_LEDS);
}

// ---------------- codes ----------------
static inline uint32_t gray(uint32_t v) { return v ^ (v >> 1); }

// Johnson counter, 5 LEDs, states 0..9: LED i is on for states i+1 .. i+5
static inline bool johnson(int state, int led) { return ((state - led - 1 + 20) % 10) < 5; }

static inline int64_t mod_day(int64_t t) { int64_t r = t % DAY_US; return r < 0 ? r + DAY_US : r; }

static volatile uint8_t mode = M_RUN;
static volatile uint8_t global_brightness = GLOBAL_DEFAULT;

// fill s.on[] for UTC time t (us since 1970)
static void IRAM_ATTR face(Strip &s, int64_t t, bool fix, uint8_t md) {
  int64_t tod = mod_day(t);
  uint32_t sec = (uint32_t)(tod / 1000000);
  uint32_t gday = gray(sec + 22336);                 // codes 22336 .. 108735 of 2^17: cyclic
  uint32_t gs = gray(sec % 60 + 2), gm = gray(sec / 60 % 60 + 2), gh = gray(sec / 3600 + 20);   // 6 bits: codes 20..43 of 64
  bool half0 = tod % 1000000 < 500000;              // first half of the second
  int state[7];
  uint32_t u = (uint32_t)(tod % 1000000) / STEP_US;  // steps within the second
  for (int d = 0; d < 7; d++, u /= 10) state[d] = u % 10;
  for (int i = 0; i < s.n; i++) {
    const Slot &q = s.slot[i];
    bool v = false;
    switch (q.kind) {
      case K_GAP: v = false; break;
      case K_REF: v = q.a == 0 || fix || half0; break;   // slow ON: .0-.5 s without a fix
      case K_SEP: v = !SEP_BLINK || half0; break;
      case K_FIX: v = fix || !half0; break;              // no fix: .5-1.0 s, alternating with ON
      case K_JOHN: v = johnson(state[q.a], q.b); break;
      case K_GDAY: v = (gday >> q.a) & 1; break;
      case K_GS: v = (gs >> q.a) & 1; break;
      case K_GM: v = (gm >> q.a) & 1; break;
      case K_GH: v = (gh >> q.a) & 1; break;
    }
    if (md == M_ALL_ON) v = q.kind != K_GAP;
    else if (md == M_ALL_OFF) v = false;
    s.on[i] = v;
  }
}

static void IRAM_ATTR pack(Strip &s, int k) {
  uint8_t *p = s.buf[k] + 4;                            // start frame: 4 zero bytes (left as allocated)
  uint8_t g = 0xE0 | (global_brightness & 31);
  for (int i = 0; i < s.n; i++, p += 4) {
    p[0] = g;
    p[1] = p[2] = p[3] = 0;
    if (s.on[i]) {                                   // frame order: B, G, R
      uint8_t c = s.col[i];
      if (c & COL_B) p[1] = 255;
      if (c & COL_G) p[2] = 255;
      if (c & COL_R) p[3] = 255;
    }
  }
}

// ---------------- SPI ----------------
static void spi_init(Strip &s, spi_host_device_t host, int sclk, int mosi) {
  s.bytes = 4 + 4 * s.n + 4 + (s.n + 15) / 16;       // start, LEDs, SK9822 zero frame + n/2 clocks
  for (int k = 0; k < 2; k++) s.buf[k] = (uint8_t *)heap_caps_calloc(1, (s.bytes + 3) & ~3, MALLOC_CAP_DMA);
  spi_bus_config_t bc = {};
  bc.mosi_io_num = mosi;
  bc.miso_io_num = -1;
  bc.sclk_io_num = sclk;
  bc.quadwp_io_num = -1;
  bc.quadhd_io_num = -1;
  bc.max_transfer_sz = 512;
  ESP_ERROR_CHECK(spi_bus_initialize(host, &bc, SPI_DMA_CH_AUTO));
  spi_device_interface_config_t dc = {};
  dc.mode = 0;
  dc.clock_speed_hz = SPI_HZ;
  dc.spics_io_num = -1;
  dc.queue_size = 1;
  ESP_ERROR_CHECK(spi_bus_add_device(host, &dc, &s.dev));
  ESP_ERROR_CHECK(spi_device_acquire_bus(s.dev, portMAX_DELAY));
  for (int k = 0; k < 2; k++) {
    memset(&s.tr[k], 0, sizeof(s.tr[k]));
    s.tr[k].length = 8 * s.bytes;
    s.tr[k].tx_buffer = s.buf[k];
  }
}

// ---------------- time model ----------------
// utc_us = base_utc + (local_us - base_local) * rate; gen changes on a jump (face task resyncs)
static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
static Model model = {0, 0, 1.0, 0, false, false};

static inline IRAM_ATTR int64_t to_utc(const Model &m, int64_t local) {
  return m.base_utc + (int64_t)llround((double)(local - m.base_local) * m.rate);
}
static inline IRAM_ATTR int64_t to_local(const Model &m, int64_t utc) {
  return m.base_local + (int64_t)llround((double)(utc - m.base_utc) / m.rate);
}
static IRAM_ATTR Model get_model() { portENTER_CRITICAL(&mux); Model m = model; portEXIT_CRITICAL(&mux); return m; }

// date helpers (H. Hinnant's algorithms)
static int64_t days_from_civil(int y, int m, int d) {
  y -= m <= 2;
  const int era = (y >= 0 ? y : y - 399) / 400;
  const int yoe = y - era * 400;
  const int doy = (153 * (m + (m > 2 ? -3 : 9)) + 2) / 5 + d - 1;
  const int doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
  return (int64_t)era * 146097 + doe - 719468;
}
static void civil_from_days(int64_t z, int &y, int &m, int &d) {
  z += 719468;
  const int64_t era = (z >= 0 ? z : z - 146096) / 146097;
  const int doe = (int)(z - era * 146097);
  const int yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
  const int doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
  const int mp = (5 * doy + 2) / 153;
  d = doy - (153 * mp + 2) / 5 + 1;
  m = mp + (mp < 10 ? 3 : -9);
  y = (int)(yoe + era * 400) + (m <= 2);
}

static const char *time_src = "boot";                // boot / serial / ntp (gps: model.gps)
static volatile bool face_pause = true;              // NTP / boot: one all-off frame, then no SPI traffic
static volatile bool face_paused = false;            // the face task is idle (acknowledges face_pause)

static void set_utc(int64_t utc_us) {                // demo mode: anchor now at utc_us
  int64_t now = esp_timer_get_time();
  portENTER_CRITICAL(&mux);
  model.base_local = now;
  model.base_utc = utc_us;
  model.gen++;
  portEXIT_CRITICAL(&mux);
}

static volatile bool cal_on = false;                 // calibration window active: switch or serial K
static volatile bool cal_soft = false;               // serial K (not kept across a reboot)

// ---------------- face task (core 1) ----------------
static Stats stats = {0, 0, 0, 0, 1000000, 0, 0};

// IRAM: the per-step code must not depend on where other code lands in the flash cache (a build once
// took 27-45 us instead of 10 for the SPI start; the driver call itself stays in flash)
static void IRAM_ATTR face_task(void *) {
  spi_init(fast, SPI3_HOST, FAST_SCLK, FAST_MOSI);   // VSPI
  spi_init(slow, SPI2_HOST, SLOW_SCLK, SLOW_MOSI);   // HSPI
#if MARK_PIN >= 0
  pinMode(MARK_PIN, OUTPUT);
#endif
  uint32_t gen = 0xffffffff;
  int64_t next = 0;
  int k = 0;                                         // buffer being filled; the other may be on the wire
  bool fast_busy = false, slow_busy = false;
  for (;;) {
    if (face_pause) {                                // LEDs off and the strips' clocks quiet (WiFi / RF)
      if (fast_busy) spi_device_polling_end(fast.dev, portMAX_DELAY);
      if (slow_busy) spi_device_polling_end(slow.dev, portMAX_DELAY);
      fast_busy = slow_busy = false;
      face(fast, 0, false, M_ALL_OFF); pack(fast, k);
      face(slow, 0, false, M_ALL_OFF); pack(slow, k);
      spi_device_polling_transmit(fast.dev, &fast.tr[k]);
      spi_device_polling_transmit(slow.dev, &slow.tr[k]);
      face_paused = true;
      while (face_pause) vTaskDelay(pdMS_TO_TICKS(5));
      face_paused = false;
      gen = 0xffffffff;                              // resync on the (new) time
      continue;
    }
    Model m = get_model();
    int64_t now = esp_timer_get_time();
    bool resync = m.gen != gen || to_local(m, next) < now - STEP_US;
    if (resync) {                                    // time set or fell behind: next step from now
      gen = m.gen;
      next = (to_utc(m, now) / STEP_US + 3) * STEP_US;
    }
    int64_t sub = mod_day(next) % 1000000;
    bool slow_due = resync || sub == 0 || sub == 500000;   // .5: colons, ON / FIX blink
    uint8_t md = mode;
    if (md == M_RUN && cal_on) {                     // calibration window: all LEDs on (gaps dark)
      uint32_t sm = (uint32_t)(mod_day(next) / 1000000 % 60);
      if (sm >= CAL_START_S && sm < CAL_START_S + CAL_LEN_S) md = M_ALL_ON;
    }
    face(fast, next, m.fix, md);                     // built while the last transfer still runs
    pack(fast, k);
    if (slow_due) { face(slow, next, m.fix, md); pack(slow, k); }
    if (fast_busy) spi_device_polling_end(fast.dev, portMAX_DELAY);
    if (slow_busy) spi_device_polling_end(slow.dev, portMAX_DELAY);
    fast_busy = slow_busy = false;
    int64_t target = to_local(m, next) - LEAD_US;
    int64_t t_go;
    while ((t_go = esp_timer_get_time()) < target) { }
#if MARK_PIN >= 0
    if (sub == 0) REG_WRITE(GPIO_OUT_W1TS_REG, 1UL << MARK_PIN);
    else if (sub == 500000) REG_WRITE(GPIO_OUT_W1TC_REG, 1UL << MARK_PIN);
#endif
    spi_device_polling_start(fast.dev, &fast.tr[k], portMAX_DELAY);
    int64_t t_fast = esp_timer_get_time();
    fast_busy = true;
    if (slow_due) { spi_device_polling_start(slow.dev, &slow.tr[k], portMAX_DELAY); slow_busy = true; }
    k ^= 1;
    int64_t late = t_go - target, setup = t_fast - t_go;
    portENTER_CRITICAL(&mux);
    if (late > stats.late_max) { stats.late_max = late; stats.late_at = sub; }
    if (late > 2) stats.late_over++;
    if (setup > stats.setup_max) stats.setup_max = setup;
    if (setup < stats.setup_min) stats.setup_min = setup;
    stats.steps++;
    if (resync) stats.resync++;
    portEXIT_CRITICAL(&mux);
    next += STEP_US;
  }
}

// ---------------- GPS (core 0) ----------------
static volatile int64_t pps_local = 0;
static volatile uint32_t pps_count = 0;
static void IRAM_ATTR on_pps() { pps_local = esp_timer_get_time(); pps_count = pps_count + 1; }

static int64_t last_pps_local = 0, last_pps_utc = 0;
static double rate_ema = 1.0;
static int64_t pps_resid = 0;                        // last PPS minus the model's prediction (us)

static void on_rmc(char *line) {                     // $GxRMC,hhmmss.ss,A,...,ddmmyy,...
  char *f[16];
  int n = 0;
  for (char *p = line; n < 16 && p; ) { f[n++] = p; p = strchr(p, ','); if (p) *p++ = 0; }
  if (n < 10 || f[2][0] != 'A' || strlen(f[1]) < 6 || strlen(f[9]) < 6) return;
  int hh = (f[1][0] - '0') * 10 + f[1][1] - '0', mi = (f[1][2] - '0') * 10 + f[1][3] - '0';
  int ss = (f[1][4] - '0') * 10 + f[1][5] - '0';
  int dd = (f[9][0] - '0') * 10 + f[9][1] - '0', mo = (f[9][2] - '0') * 10 + f[9][3] - '0';
  int yy = 2000 + (f[9][4] - '0') * 10 + f[9][5] - '0';
  int64_t utc = (days_from_civil(yy, mo, dd) * 86400LL + hh * 3600 + mi * 60 + ss) * 1000000LL;
  int64_t pl = pps_local, now = esp_timer_get_time();
  if (now - pl > 900000) return;                     // RMC belongs to the PPS just before it
  if (last_pps_local && utc - last_pps_utc == 1000000) {
    int64_t period = pl - last_pps_local;
    if (llabs(period - 1000000) < 200) rate_ema += 0.1 * (1e6 / (double)period - rate_ema);
  }
  Model m = get_model();
  pps_resid = m.gps ? pl - to_local(m, utc) : 0;
  portENTER_CRITICAL(&mux);
  if (!model.gps || llabs(pps_resid) > 50) model.gen++;   // jump: the face resyncs
  model.base_local = pl;
  model.base_utc = utc;
  model.rate = rate_ema;
  model.fix = true;
  model.gps = true;
  portEXIT_CRITICAL(&mux);
  last_pps_local = pl;
  last_pps_utc = utc;
}

static char gps_line[100];
static int gps_len = 0;
static void poll_gps() {
  while (Serial2.available()) {
    char c = Serial2.read();
    if (c == '\n' || c == '\r') {
      gps_line[gps_len] = 0;
      if (gps_len > 6 && gps_line[0] == '$' && !strncmp(gps_line + 3, "RMC", 3)) on_rmc(gps_line);
      gps_len = 0;
    } else if (gps_len < (int)sizeof(gps_line) - 1) {
      gps_line[gps_len++] = c;
    }
  }
  if (model.fix && esp_timer_get_time() - pps_local > 1500000) {
    portENTER_CRITICAL(&mux);
    model.fix = false;                               // lock lost: keep running on the last model
    portEXIT_CRITICAL(&mux);
  }
}

// ---------------- self test ----------------
// Every group changes at most one LED per step; Johnson decades run through 10 distinct states;
// the Gray time of day is distinct for every second and cyclic over midnight.
static Strip tfast, tslow;                           // copies: the face task owns fast / slow
static bool self_test() {
  bool ok = true;
  uint8_t prev[MAX_SLOTS];
  tfast = fast;
  tslow = slow;
  Strip &fast = tfast, &slow = tslow;
  int64_t t0 = 86399LL * 1000000LL - 300000;         // across midnight
  face(fast, t0, true, M_RUN);
  memcpy(prev, fast.on, fast.n);
  for (int64_t k = 1; k <= 20000; k++) {             // 2 s of 0.1 ms steps
    face(fast, t0 + k * STEP_US, true, M_RUN);
    int changes[8] = {0};
    for (int i = 0; i < fast.n; i++) if (fast.on[i] != prev[i]) changes[fast.slot[i].group & 7]++;
    for (int d = 0; d < FAST_DECADES; d++) {
      int expect = ((t0 + k * STEP_US) % (STEP_US * POW10[d])) == 0;
      if (changes[d] != expect) { ok = false; Serial.printf("FAIL fast decade %d step %lld\n", d, k); }
    }
    memcpy(prev, fast.on, fast.n);
  }
  uint8_t *seen = (uint8_t *)calloc(1 << 14, 1);     // 2^17 bits
  face(slow, 0, true, M_RUN);
  memcpy(prev, slow.on, slow.n);
  for (int64_t s = 1; s <= 86400; s++) {             // a whole day, back to 00:00:00
    face(slow, s * 1000000LL, true, M_RUN);
    int changes[8] = {0};
    for (int i = 0; i < slow.n; i++) if (slow.on[i] != prev[i]) changes[slow.slot[i].group & 7]++;
    for (int g = 0; g < 3; g++) if (changes[g] > 1) { ok = false; Serial.printf("FAIL slow %lld\n", s); }
    uint32_t code = gray((uint32_t)(s % 86400) + 22336);
    if (seen && s < 86400) {
      if (seen[code >> 3] & (1 << (code & 7))) { ok = false; Serial.printf("FAIL dup %lld\n", s); }
      seen[code >> 3] |= 1 << (code & 7);
    }
    memcpy(prev, slow.on, slow.n);
  }
  free(seen);
  return ok;
}

// ---------------- serial (core 0) ----------------
static const char *color_name(uint8_t c) {
  static const char *n[] = {"off", "blue", "green", "cyan", "red", "magenta", "yellow", "white"};
  return n[c & 7];
}

static void print_layout(Strip &s) {
  Serial.printf("%s strip: %d LEDs, %d bytes, %.1f us per transfer\n", s.name, s.n, s.bytes,
                8e6 * s.bytes / SPI_HZ);
  for (int i = 0; i < s.n; i++) {
    const Slot &q = s.slot[i];
    const char *k[] = {"gap", "REF", "FIX", "john", "gday", "sec", "min", "hour", "SEP"};
    if (q.kind == K_JOHN) Serial.printf("  %2d %s %g ms led %d", i, k[q.kind], 0.1 * POW10[q.a], q.b);
    else if (q.kind >= K_GDAY) Serial.printf("  %2d %s bit %d", i, k[q.kind], q.a);
    else Serial.printf("  %2d %s", i, k[q.kind]);
    Serial.printf("%s%s\n", q.kind == K_GAP ? "" : "  ", q.kind == K_GAP ? "" : color_name(s.col[i]));
  }
}

static void help() {
  Serial.println("T hh:mm:ss[.f]  D yyyy-mm-dd  U unix[.f]  N NTP sync (WiFi)  A all on  O all off  R run  "
                 "G 0..31  L layout  X self test  Q time (us)  K calibration window  ? help");
  Serial.println("C <part> <colour>: part 0..3 = fast decade 0.1/1/10/100 ms, F fast REF, S seconds, "
                 "M minutes, H hours, T all three, P colons, R slow REF, X FIX, * all; colour: r g b (rg = yellow), w");
}

// NTP over WiFi (only with secrets.h): one SNTP time sets the clock, then WiFi goes off again so it
// cannot disturb the face. Runs in the io task (core 0); the face task on core 1 keeps going. A few ms
// accurate: a start for the seconds, the GPS PPS takes over once locked (then NTP is skipped).
static void ntp_sync() {
#ifdef WIFI_SSID
  if (get_model().fix) { Serial.println("GPS lock: NTP skipped"); return; }
  Serial.printf("NTP: WiFi '%s' ...\n", WIFI_SSID);
  face_pause = true;                                 // LEDs off, no SPI clocking while WiFi is on
  for (int i = 0; i < 100 && !face_paused; i++) vTaskDelay(pdMS_TO_TICKS(2));
  WiFi.persistent(false);                            // no NVS writes
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  int64_t t0 = esp_timer_get_time();
  while (WiFi.status() != WL_CONNECTED && esp_timer_get_time() - t0 < 20000000) vTaskDelay(pdMS_TO_TICKS(100));
  if (WiFi.status() != WL_CONNECTED) {
    int st = WiFi.status();
    const char *why = st == WL_NO_SSID_AVAIL ? "network not found" : st == WL_CONNECT_FAILED ? "refused (password?)"
                    : st == WL_CONNECTION_LOST ? "connection lost" : st == WL_DISCONNECTED ? "disconnected (password?)"
                    : "status";
    Serial.printf("NTP: no WiFi connection (20 s, %s, %d): clock not set\n", why, st);
    WiFi.disconnect();
    int n = WiFi.scanNetworks();                     // is it there at all? (2.4 GHz only)
    bool seen = false;
    for (int i = 0; i < n; i++)
      if (WiFi.SSID(i) == WIFI_SSID) {
        seen = true;
        Serial.printf("NTP: '%s' is seen: channel %d, %d dBm, %s\n", WIFI_SSID, WiFi.channel(i), WiFi.RSSI(i),
                      WiFi.encryptionType(i) == WIFI_AUTH_OPEN ? "open" : "encrypted");
      }
    if (!seen) Serial.printf("NTP: '%s' not among %d networks seen (2.4 GHz only: a 5 GHz-only network "
                             "is invisible to the ESP32)\n", WIFI_SSID, n);
    WiFi.scanDelete();
  } else {
    Serial.printf("NTP: WiFi up: IP %s, gateway %s, DNS %s, %d dBm\n", WiFi.localIP().toString().c_str(),
                  WiFi.gatewayIP().toString().c_str(), WiFi.dnsIP().toString().c_str(), WiFi.RSSI());
    IPAddress srv_ip;
    if (WiFi.hostByName(NTP_SERVER, srv_ip)) Serial.printf("NTP: %s = %s\n", NTP_SERVER, srv_ip.toString().c_str());
    else Serial.printf("NTP: %s does not resolve (DNS)\n", NTP_SERVER);
    String gw = WiFi.gatewayIP().toString();
    const char *servers[] = {NTP_SERVER, gw.c_str()};    // then the router (many serve NTP)
    const int waits_s[] = {12, 6};
    bool done = false;
    const char *used = nullptr;
    for (int k = 0; k < 2 && !done; k++) {
      struct timeval zero = {0, 0};
      settimeofday(&zero, nullptr);                  // so a set system time means: this sync arrived
      sntp_set_sync_mode(SNTP_SYNC_MODE_IMMED);
      sntp_set_time_sync_notification_cb(nullptr);
      configTime(0, 0, servers[k]);
      t0 = esp_timer_get_time();
      while (!done && esp_timer_get_time() - t0 < waits_s[k] * 1000000LL) {   // (sntp_get_sync_status
        vTaskDelay(pdMS_TO_TICKS(20));                                       //  resets after COMPLETED)
        done = time(nullptr) > 1700000000;
      }
      if (done) used = servers[k];
      else Serial.printf("NTP: no answer from %s (%d s)\n", servers[k], waits_s[k]);
      if (!done) esp_sntp_stop();
    }
    if (!done) {
      Serial.println("NTP: clock not set");
    } else {
      struct timeval tv;
      portDISABLE_INTERRUPTS();                      // system time and esp_timer read together
      gettimeofday(&tv, nullptr);
      int64_t local = esp_timer_get_time();
      portENABLE_INTERRUPTS();
      int64_t utc = (int64_t)tv.tv_sec * 1000000LL + tv.tv_usec + (esp_timer_get_time() - local);
      if (!get_model().fix) { set_utc(utc); time_src = "ntp"; }
      Serial.printf("NTP: clock set from %s\n", used);
    }
    esp_sntp_stop();
  }
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  esp_wifi_deinit();                                 // unload the driver too: WiFi is off for good
  // (no restart: a restart kept the system time but lost the boot, ~250 ms: camera test 2026-12-24)
  if (getCpuFrequencyMhz() != 240) {                 // WiFi left the CPU at 80 MHz: the SPI start took 3x
    Serial.printf("NTP: CPU at %u MHz after WiFi: back to 240\n", getCpuFrequencyMhz());
    setCpuFrequencyMhz(240);
  }
  vTaskDelay(pdMS_TO_TICKS(300));                    // let the radio shut down before the face runs again
  face_pause = false;
#else
  Serial.println("NTP: no secrets.h (WIFI_SSID / WIFI_PASS): built without WiFi");
#endif
}

static void set_color(const char *arg) {
  char part[4] = {0}, spec[8] = {0};
  if (sscanf(arg, " %3s %7s", part, spec) != 2) { help(); return; }
  uint8_t c = 0;
  for (const char *q = spec; *q; q++) {
    char ch = tolower(*q);
    c |= ch == 'r' ? COL_R : ch == 'g' ? COL_G : ch == 'b' ? COL_B : ch == 'w' ? 7 : 0;
  }
  if (!c) { Serial.println("colour: letters r g b, or w"); return; }
  char p0 = toupper(part[0]);
  if (p0 >= '0' && p0 < '0' + (int)sizeof(fast_colors)) fast_colors[p0 - '0'] = c;
  else if (p0 == 'F') fast_ref_color = c;
  else if (p0 == 'S') sec_color = c;
  else if (p0 == 'M') min_color = c;
  else if (p0 == 'H') hour_color = c;
  else if (p0 == 'T') sec_color = min_color = hour_color = c;
  else if (p0 == 'R') slow_ref_color = c;
  else if (p0 == 'X') fix_color = c;
  else if (p0 == 'P') sep_color = c;
  else if (p0 == '*') {
    for (auto &f : fast_colors) f = c;
    fast_ref_color = sec_color = min_color = hour_color = slow_ref_color = fix_color = sep_color = c;
  } else { help(); return; }
  apply_colors();
  Serial.printf("colour %s: %s\n", part, color_name(c));
}

static void command(char *c) {
  Model m = get_model();
  int64_t utc = to_utc(m, esp_timer_get_time());
  int64_t day = utc >= 0 ? utc / DAY_US : (utc - DAY_US + 1) / DAY_US;
  switch (toupper(c[0])) {
    case 'T': {
      int hh, mi; double ss;
      if (sscanf(c + 1, "%d:%d:%lf", &hh, &mi, &ss) == 3) {
        if (m.fix) { Serial.println("GPS lock: T ignored"); break; }
        set_utc(day * DAY_US + (int64_t)hh * 3600000000LL + (int64_t)mi * 60000000LL + llround(ss * 1e6));
        time_src = "serial";
      } else Serial.println("T hh:mm:ss[.f]");
      break;
    }
    case 'D': {
      int y, mo, d;
      if (sscanf(c + 1, "%d-%d-%d", &y, &mo, &d) == 3) {
        if (m.fix) { Serial.println("GPS lock: D ignored"); break; }
        set_utc(days_from_civil(y, mo, d) * DAY_US + mod_day(utc));
        time_src = "serial";
      } else Serial.println("D yyyy-mm-dd");
      break;
    }
    case 'U': {
      double u;
      if (sscanf(c + 1, "%lf", &u) == 1 && !m.fix) { set_utc(llround(u * 1e6)); time_src = "serial"; }
      break;
    }
    case 'A': mode = M_ALL_ON; break;
    case 'O': mode = M_ALL_OFF; break;
    case 'R': mode = M_RUN; break;
    case 'G': { int g; if (sscanf(c + 1, "%d", &g) == 1) global_brightness = constrain(g, 0, 31); break; }
    case 'L': print_layout(fast); print_layout(slow); break;
    case 'X': Serial.println(self_test() ? "self test OK" : "self test FAILED"); break;
    case 'N': ntp_sync(); break;
    case 'Q': Serial.printf("Q %lld\n", (long long)utc); break;   // the clock's UTC (us) at the command
    case 'K': cal_soft = !cal_soft; Serial.printf("calibration window (serial) %s\n", cal_soft ? "on" : "off");
              break;
    case 'C': set_color(c + 1); break;
    default: help();
  }
}

static void status() {
  Model m = get_model();
  portENTER_CRITICAL(&mux);
  Stats s = stats;
  stats = Stats{0, 0, 0, 0, 1000000, 0, 0};
  portEXIT_CRITICAL(&mux);
  int64_t utc = to_utc(m, esp_timer_get_time());
  int64_t day = utc >= 0 ? utc / DAY_US : (utc - DAY_US + 1) / DAY_US;
  int64_t tod = utc - day * DAY_US;
  int y, mo, d;
  civil_from_days(day, y, mo, d);
  const char *mn[] = {"run", "all-on", "all-off"};
  Serial.printf("%04d-%02d-%02d %02lld:%02lld:%02lld.%01lld UTC  %s  %s  fix %d  steps %u  late max %lld us"
                " (at .%06lld) >2 us %u  spi start %lld..%lld us  resync %u", y, mo, d, tod / 3600000000LL, tod / 60000000LL % 60,
                tod / 1000000 % 60, tod / 100000 % 10, mn[mode], m.gps ? "gps" : time_src, m.fix,
                s.steps, s.late_max, s.late_at, s.late_over, s.setup_min, s.setup_max, s.resync);
  if (m.gps) Serial.printf("  rate %+.3f ppm  pps resid %lld us", (m.rate - 1) * 1e6, pps_resid);
  Serial.printf("  cal %s  cpu %u MHz", cal_on ? "on" : "off", getCpuFrequencyMhz());
  Serial.println();
}

static void io_task(void *) {
  Serial2.begin(GPS_BAUD, SERIAL_8N1, GPS_RX, GPS_TX);
  pinMode(PPS_PIN, INPUT_PULLDOWN);
#if CAL_PIN >= 0
  pinMode(CAL_PIN, INPUT_PULLUP);
#endif
  attachInterrupt(digitalPinToInterrupt(PPS_PIN), on_pps, RISING);
  delay(200);
  Serial.println("\ncamera-test-clock: fast + slow strip, demo mode until GPS PPS + RMC");
  print_layout(fast);
  print_layout(slow);
  Serial.println(self_test() ? "self test OK" : "self test FAILED");
  help();
#ifdef WIFI_SSID
  ntp_sync();                                        // the start time; WiFi off and unloaded afterwards
#endif
  face_pause = false;
  char line[64];
  int len = 0;
  int64_t next_status = esp_timer_get_time() + 1000000;
  for (;;) {
    while (Serial.available()) {
      char c = Serial.read();
      if (c == '\n' || c == '\r') { line[len] = 0; if (len) command(line); len = 0; }
      else if (len < (int)sizeof(line) - 1) line[len++] = c;
    }
    poll_gps();
#if CAL_PIN >= 0
    cal_on = cal_soft || digitalRead(CAL_PIN) == LOW;
#else
    cal_on = cal_soft;
#endif
    if (esp_timer_get_time() >= next_status) { status(); next_status += 1000000; }
    vTaskDelay(1);
  }
}

void setup() {
  Serial.begin(115200);
  build_layout();
  apply_colors();
  set_utc(days_from_civil(2026, 1, 1) * DAY_US);     // until set: 2026-01-01 00:00:00 at boot
  // setup() runs on core 1: WiFi / lwIP started here would put their interrupts on the face's core
  // (the SPI start then took 28-45 us instead of 10). The io task (core 0) does the NTP start while the
  // face task waits, LEDs off and the strips quiet.
  xTaskCreatePinnedToCore(face_task, "face", 4096, nullptr, configMAX_PRIORITIES - 1, nullptr, 1);  // paused
  xTaskCreatePinnedToCore(io_task, "io", 8192, nullptr, 2, nullptr, 0);
}

void loop() { vTaskDelete(nullptr); }                // core 1 belongs to the face task
