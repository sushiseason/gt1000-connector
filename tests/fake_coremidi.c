/* A stand-in for macOS's CoreMIDI + CoreFoundation, for testing the ctypes
   calls on Linux. Same function names and argument types as Apple's headers.
   Endpoints: sources 11,12 ; destinations 21,22. */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef void (*ReadProc)(const void *pktlist, void *readRefCon, void *srcRefCon);
/* Like Apple's library: these constants are NULL until the library has been used once. */
const void *kMIDIPropertyDisplayName = 0;
const void *kMIDIPropertyName = 0;
static void wake(void) { kMIDIPropertyDisplayName = "display"; kMIDIPropertyName = "name"; }
const void *kCFRunLoopDefaultMode = "default";

static ReadProc g_proc; static void *g_refcon[64]; static uint32_t g_connected[64]; static int g_nconn;
static unsigned char g_last[70000]; static int g_lastlen; static uint32_t g_lastdest; static int g_sends;
static int g_pumps, g_live_strings, g_ports, g_clients; static int g_fail_send;
static int g_nsrc = 2, g_ndst = 2;

void *CFStringCreateWithCString(void *alloc, const char *s, uint32_t enc) { g_live_strings++; return strdup(s); }
unsigned char CFStringGetCString(void *ref, char *buf, long size, uint32_t enc) {
  if ((long)strlen((char *)ref) >= size) return 0; strcpy(buf, (char *)ref); return 1; }
void CFRelease(void *ref) { g_live_strings--; free(ref); }
int32_t CFRunLoopRunInMode(void *mode, double secs, unsigned char ret) { g_pumps++; return 1; }

int32_t MIDIClientCreate(void *name, void *proc, void *refcon, uint32_t *out) { wake(); g_clients++; *out = 1000; return name ? 0 : -50; }
int32_t MIDIClientDispose(uint32_t c) { g_clients--; return 0; }
int32_t MIDIInputPortCreate(uint32_t client, void *name, ReadProc proc, void *refcon, uint32_t *out) {
  if (client != 1000) return -50; g_proc = proc; g_ports++; *out = 2000; return 0; }
int32_t MIDIOutputPortCreate(uint32_t client, void *name, uint32_t *out) { if (client != 1000) return -50; g_ports++; *out = 3000; return 0; }
int32_t MIDIPortDispose(uint32_t p) { g_ports--; return 0; }
unsigned long MIDIGetNumberOfSources(void) { wake(); return g_nsrc; }
uint32_t MIDIGetSource(unsigned long i) { return 11 + (uint32_t)i; }
unsigned long MIDIGetNumberOfDestinations(void) { return g_ndst; }
uint32_t MIDIGetDestination(unsigned long i) { return 21 + (uint32_t)i; }
static int g_blank_calls;   /* the first N name requests fail, as seen on a real Mac */
void fake_blank(int n) { g_blank_calls = n; }
int32_t MIDIObjectGetStringProperty(uint32_t obj, const void *key, void **out) {
  if (g_blank_calls > 0) { g_blank_calls--; return -10835; }
  const char *n = (obj == 11 || obj == 21) ? "GT-1000" : (obj == 12 || obj == 22) ? "GT-1000 DAW CTRL" : NULL;
  if (!key || !n || key != kMIDIPropertyDisplayName) return -10835;
  g_live_strings++; *out = strdup(n); return 0; }
int32_t MIDIPortConnectSource(uint32_t port, uint32_t src, void *refcon) {
  if (port != 2000 || g_nconn >= 64) return -50; g_connected[g_nconn] = src; g_refcon[g_nconn++] = refcon; return 0; }
int32_t MIDIPortDisconnectSource(uint32_t port, uint32_t src) { g_nconn = 0; return 0; }
int32_t MIDISend(uint32_t port, uint32_t dest, const unsigned char *pktlist) {
  if (g_fail_send) return -10832; if (port != 3000) return -50;
  uint32_t n; memcpy(&n, pktlist, 4); if (n != 1) return -50;
  uint16_t len; memcpy(&len, pktlist + 12, 2);
  memcpy(g_last, pktlist + 14, len); g_lastlen = len; g_lastdest = dest; g_sends++; return 0; }

/* test helpers */
int fake_last(unsigned char *out, uint32_t *dest) { memcpy(out, g_last, g_lastlen); *dest = g_lastdest; return g_lastlen; }
int fake_counter(int which) { return which == 0 ? g_pumps : which == 1 ? g_live_strings : which == 2 ? g_ports : which == 3 ? g_clients : which == 4 ? g_nconn : g_sends; }
void fake_set(int which, int v) { if (which == 0) g_fail_send = v; else if (which == 1) g_nsrc = v; else g_ndst = v; }
/* deliver a ready-made packet list from source index i, on the caller's thread */
void fake_deliver(const unsigned char *pktlist, int i) { if (g_proc && i < g_nconn) g_proc(pktlist, NULL, g_refcon[i]); }
