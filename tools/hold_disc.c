// hold_disc: keeps an optical disc IN the drive while macOS's lock-screen logic refuses to mount it.
// Why: when the console is locked, loginwindow denies the mount and then calls DADiskEject. Disk Arbitration
// uses "any dissenter wins", so this helper registers as a dissenter for ejects of OPTICAL media only.
// It never mounts or ejects anything itself.
//
// usage: hold_disc [seconds=0] [watch_pid=0] [state_dir]
//   seconds   0 = run until stopped (daemon mode); >0 = exit after that many seconds
//   watch_pid exit when this process is gone (live-once mode), 0 = do not watch
//   state_dir folder for allow-eject and hold_disc.pid (default: $HOME/disc-autorip/state)
// Ejects are allowed while the file <state_dir>/allow-eject exists (autorip creates it around its own eject).
// Writes its pid to <state_dir>/hold_disc.pid and removes it on exit. SIGTERM/SIGINT exit cleanly.
#include <DiskArbitration/DiskArbitration.h>
#include <CoreFoundation/CoreFoundation.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <time.h>

static char allow_path[1024], pid_path[1024];
static volatile sig_atomic_t stop_flag = 0;
static int watch_pid = 0;
static time_t deadline = 0;

static void on_sig(int s) { (void)s; stop_flag = 1; }

static int is_optical(DADiskRef d) {
    int optical = 0;
    CFDictionaryRef desc = DADiskCopyDescription(d);
    if (!desc) return 0;
    CFStringRef kind = CFDictionaryGetValue(desc, kDADiskDescriptionMediaKindKey);
    if (kind) {
        char buf[128]; buf[0] = 0; CFStringGetCString(kind, buf, sizeof buf, kCFStringEncodingUTF8);
        if (strstr(buf, "DVD") || strstr(buf, "BD") || strstr(buf, "CD")) optical = 1;
    }
    CFRelease(desc);
    return optical;
}
static DADissenterRef eject_approval(DADiskRef disk, void *ctx) {
    const char *bsd = DADiskGetBSDName(disk);
    if (access(allow_path, F_OK) == 0) { fprintf(stderr, "%ld eject of %s allowed (flag file)\n", (long)time(NULL), bsd ? bsd : "?"); fflush(stderr); return NULL; }
    if (!is_optical(disk)) return NULL;
    fprintf(stderr, "%ld DENIED eject of optical %s\n", (long)time(NULL), bsd ? bsd : "?"); fflush(stderr);
    return DADissenterCreate(kCFAllocatorDefault, kDAReturnNotPermitted, CFSTR("disc-autorip: holding disc while screen is locked"));
}
static void tick(CFRunLoopTimerRef t, void *info) {
    if (watch_pid > 0 && kill(watch_pid, 0) != 0) stop_flag = 1;
    if (deadline && time(NULL) >= deadline) stop_flag = 1;
    if (stop_flag) CFRunLoopStop(CFRunLoopGetCurrent());
}
int main(int argc, char **argv) {
    int secs = argc > 1 ? atoi(argv[1]) : 0;
    watch_pid = argc > 2 ? atoi(argv[2]) : 0;
    if (secs > 0) deadline = time(NULL) + secs;
    char state_dir[900];
    if (argc > 3 && argv[3][0]) snprintf(state_dir, sizeof state_dir, "%s", argv[3]);
    else snprintf(state_dir, sizeof state_dir, "%s/disc-autorip/state", getenv("HOME") ? getenv("HOME") : ".");
    snprintf(allow_path, sizeof allow_path, "%s/allow-eject", state_dir);
    snprintf(pid_path, sizeof pid_path, "%s/hold_disc.pid", state_dir);
    signal(SIGTERM, on_sig); signal(SIGINT, on_sig); signal(SIGHUP, on_sig);
    DASessionRef s = DASessionCreate(kCFAllocatorDefault);
    if (!s) { fprintf(stderr, "no DA session\n"); return 1; }
    DARegisterDiskEjectApprovalCallback(s, NULL, eject_approval, NULL);
    DASessionScheduleWithRunLoop(s, CFRunLoopGetCurrent(), kCFRunLoopDefaultMode);
    CFRunLoopTimerRef tm = CFRunLoopTimerCreate(kCFAllocatorDefault, CFAbsoluteTimeGetCurrent() + 1, 1.0, 0, 0, tick, NULL);
    CFRunLoopAddTimer(CFRunLoopGetCurrent(), tm, kCFRunLoopDefaultMode);
    FILE *pf = fopen(pid_path, "w"); if (pf) { fprintf(pf, "%d\n", getpid()); fclose(pf); }
    fprintf(stderr, "%ld hold_disc running (pid %d, secs %d, watch %d)\n", (long)time(NULL), getpid(), secs, watch_pid); fflush(stderr);
    CFRunLoopRun();
    unlink(pid_path);
    fprintf(stderr, "%ld hold_disc exiting\n", (long)time(NULL));
    return 0;
}
