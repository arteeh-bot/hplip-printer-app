#!/usr/bin/env python3
"""Check the production plugin page without PAPPL or a printer."""
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PluginPage(unittest.TestCase):
    def test_install_controls(self):
        source = (ROOT / "hplip-printer-app.c").read_text()
        policy = re.search(r"^#define HPLIP_CAN_INSTALL_PLUGIN .*", source,
                           re.MULTILINE).group()
        # Compile the actual status panel with output-only PAPPL substitutes.
        panel = source.split("// Show plugin status and buttons", 1)[1]
        panel = panel[panel.index("papplClientHTMLPuts"):]
        panel = panel.split("if (plugin_status != HPLIP_PLUGIN_NOT_INSTALLED && licensetext)", 1)[0]
        harness = r'''
#include <stdio.h>
#include <stdlib.h>
static unsigned int test_uid;
#define getuid() test_uid
#define HPLIP_PLUGIN_NOT_INSTALLED 0
#define HPLIP_PLUGIN_INSTALLED 1
#define HPLIP_PLUGIN_OUTDATED 2
#define papplClientHTMLPuts(client, text) fputs(text, stdout)
#define papplClientHTMLPrintf(client, ...) printf(__VA_ARGS__)
#define papplClientGetURI(client) "/plugin"
#define papplClientHTMLStartForm(client, uri, secure) puts("<form>")
'''
        harness += policy + r'''
int main(int argc, char **argv) {
  (void)argc;
  test_uid = (unsigned int)atoi(argv[1]);
  int plugin_status = atoi(argv[2]);
  const char *uri;
'''
        harness += panel + '\n(void)uri;\nreturn 0;\n}\n'
        with tempfile.TemporaryDirectory(prefix="hp-plugin-page-") as temp:
            path = Path(temp)
            (path / "page.c").write_text(harness)
            for oci in (0, 1):
                subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
                    "-std=c99", "-Wall", "-Wextra", "-Werror",
                    f"-DHPLIP_OCI={oci}", str(path / "page.c"),
                    "-o", str(path / "page"),
                ], check=True)
                for uid in (0, 65532):
                    for status, label in enumerate(("Install Plugin",
                                                    "Re-install Plugin",
                                                    "Update Plugin",
                                                    "Install/Update Plugin")):
                        with self.subTest(oci=oci, uid=uid, status=status):
                            html = subprocess.check_output([
                                str(path / "page"), str(uid), str(status),
                            ], text=True)
                            allowed = bool(oci or uid == 0)
                            self.assertEqual('value="install-plugin"' in html, allowed)
                            self.assertEqual("which can be installed here." in html, allowed)
                            self.assertEqual("hp-plugin</font>" in html,
                                             not allowed and status != 1)
                            if allowed:
                                self.assertIn(f">{label}</button>", html)
                                self.assertEqual('value="remove-plugin"' in html,
                                                 bool(oci and status != 0))

    def test_startup_update_retries(self):
        source = (ROOT / "hplip-printer-app.c").read_text()
        helpers = source[source.index("// Called with plugin_install_mutex held."):]
        helpers = helpers.split("// 'hplip_plugin_support()'", 1)[0]
        startup = source[source.index("void\nhplip_plugin_support(void *data)"):]
        startup = startup.split("// The plugin page is an admin form", 1)[0]
        harness = r'''
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>

typedef int pappl_system_t;
typedef int pr_printer_app_global_data_t;
typedef enum { HPLIP_PLUGIN_NOT_INSTALLED, HPLIP_PLUGIN_INSTALLED,
               HPLIP_PLUGIN_OUTDATED } hplip_plugin_status_t;
#define HPLIP_CAN_INSTALL_PLUGIN 1
#define papplLog(system, ...) ((void)(system))
#define prGetSystem(data) (data)
static pthread_mutex_t plugin_install_mutex = PTHREAD_MUTEX_INITIALIZER;
static bool plugin_license_pending;
static hplip_plugin_status_t status = HPLIP_PLUGIN_OUTDATED;
static int downloads, installs, waits, detached;
static const char *scenario;
static void *(*worker)(void *);

static hplip_plugin_status_t hplip_plugin_status(pappl_system_t *system) {
  if (!system)
    assert(pthread_mutex_trylock(&plugin_install_mutex) != 0);
  return status;
}

static char *hplip_download_plugin(pappl_system_t *system, char *error, size_t size) {
  (void)system; (void)error; (void)size;
  assert(pthread_mutex_trylock(&plugin_install_mutex) != 0);
  downloads++;
  if (downloads == 1 && strcmp(scenario, "install-fails"))
    return NULL;
  if (!strcmp(scenario, "backoff") && downloads < 6)
    return NULL;
  return malloc(1);
}

static bool hplip_install_plugin(pappl_system_t *system, const char *dir) {
  (void)system; (void)dir;
  assert(pthread_mutex_trylock(&plugin_install_mutex) != 0);
  installs++;
  return !strstr(scenario, "fails");
}

// Capture the worker so the test can run it deterministically after startup.
static int capture_thread(pthread_t *thread, const pthread_attr_t *attr,
                          void *(*run)(void *), void *data) {
  (void)attr;
  assert(!worker && !data);
  worker = run;
  *thread = pthread_self();
  return 0;
}

static int detach_thread(pthread_t thread) {
  assert(pthread_equal(thread, pthread_self()));
  detached++;
  return 0;
}

static unsigned simulate_wait(unsigned seconds) {
  const unsigned expected[] = {60, 300, 900, 3600, 3600};
  assert(waits < 5 && seconds == expected[waits++]);
  assert(pthread_mutex_trylock(&plugin_install_mutex) == 0);
  if (!strcmp(scenario, "removed"))
    status = HPLIP_PLUGIN_NOT_INSTALLED;
  if (!strcmp(scenario, "updated"))
    status = HPLIP_PLUGIN_INSTALLED;
  if (!strcmp(scenario, "license"))
    plugin_license_pending = waits == 1;
  pthread_mutex_unlock(&plugin_install_mutex);
  return 0;
}

#define pthread_create capture_thread
#define pthread_detach detach_thread
#define sleep simulate_wait
''' + helpers + startup + r'''
}

int main(int argc, char **argv) {
  assert(argc == 5);
  scenario = argv[1];
  pappl_system_t system = 0;
  hplip_plugin_support(&system);
  assert(downloads == 1 && waits == 0);
  assert(detached == (worker != NULL));
  if (worker)
    worker(NULL);
  assert(downloads == atoi(argv[2]));
  assert(installs == atoi(argv[3]));
  assert(waits == atoi(argv[4]));
  return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix="hp-plugin-retry-") as temp:
            path = Path(temp)
            (path / "retry.c").write_text(harness)
            subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
                "-std=c99", "-Wall", "-Wextra", "-Werror", "-pthread",
                str(path / "retry.c"), "-o", str(path / "retry"),
            ], check=True)
            for case in (
                # Scenario, downloads, installations, waits
                ("reconnected", 2, 1, 1),
                ("removed", 1, 0, 1),
                ("updated", 1, 0, 1),
                ("install-fails", 1, 1, 0),
                ("retry-install-fails", 2, 1, 1),
                ("license", 2, 1, 2),
                ("backoff", 6, 1, 5),
            ):
                with self.subTest(scenario=case[0]):
                    subprocess.run([str(path / "retry"), *map(str, case)],
                                   check=True, timeout=5)

    def test_failed_download_keeps_its_reason(self):
        source = (ROOT / "hplip-printer-app.c").read_text()
        # Compile the actual install action with substitutes for the download
        # and the installation.
        action = source.split('!strcmp(action, "license-accepted"))\n    {\n', 1)[1]
        action = action.split('#if defined(SNAP) || HPLIP_OCI\n    else if (!strcmp(action, "remove-plugin"))', 1)[0]
        action = action.rstrip()
        self.assertTrue(action.endswith("}"))
        action = action[:-1]
        harness = r'''
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdbool.h>
#define HPLIP_PLUGIN_NOT_INSTALLED 0
#define HPLIP_PLUGIN_INSTALLED 1
#define HPLIP_PLUGIN_OUTDATED 2
#define HPLIP_CAN_INSTALL_PLUGIN 1
#define papplLog(...) ((void)0)
#define pthread_mutex_trylock(mutex) 0
static bool plugin_license_pending;
static int download_ok, installs;
static char dir[] = "/plugin-dir";
static char *hplip_download_plugin(void *system, char *error, size_t size) {
  (void)system;
  snprintf(error, size, "%s", download_ok ? "" : "no connection");
  return download_ok ? dir : NULL;
}
static char *hplip_get_uncompress_dir(void *system, int create) {
  (void)system; (void)create;
  return dir;
}
static int hplip_install_plugin(void *system, const char *plugin_dir) {
  (void)system; (void)plugin_dir;
  installs ++;
  return download_ok;
}
int main(int argc, char **argv) {
  (void)argc;
  const char *action = argv[1], *status = NULL;
  int plugin_status = atoi(argv[2]), plugin_locked = 0;
  char *plugin_dir = NULL, errmsg[512] = "", download_status[1024] = "";
  void *system = NULL;
  download_ok = atoi(argv[3]);
'''
        harness += action + r'''
  (void)system;
  if (plugin_license_pending != !strcmp(status, "Plugin downloaded."))
    return 1;
  printf("%d %s", installs, status);
  return 0;
}
'''
        failed = "0 Plugin download failed: no connection."
        cases = (
            # action, plugin status, download works, installs and status line
            ("install-plugin", 0, 0, failed),
            ("install-plugin", 2, 0, failed),
            ("install-plugin-yes", 1, 0, failed),
            ("install-plugin", 0, 1, "0 Plugin downloaded."),
            ("install-plugin", 1, 1, "0 Installing plugin"),
            ("install-plugin", 2, 1, "1 Plugin installed."),
            ("install-plugin-yes", 1, 1, "1 Plugin installed."),
            ("license-accepted", 0, 1, "1 Plugin installed."),
        )
        with tempfile.TemporaryDirectory(prefix="hp-plugin-install-") as temp:
            path = Path(temp)
            (path / "install.c").write_text(harness)
            subprocess.run(shlex.split(os.environ.get("CC", "cc")) + [
                "-std=c99", "-Wall", "-Wextra", "-Werror",
                str(path / "install.c"), "-o", str(path / "install"),
            ], check=True)
            for action, status, download, expected in cases:
                with self.subTest(action=action, status=status, download=download):
                    self.assertEqual(subprocess.check_output([
                        str(path / "install"), action, str(status), str(download),
                    ], text=True), expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
