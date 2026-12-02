"""Exercise production callbacks with SDK transport stubs; device tests cover IDF integration."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def function(source, name):
    start = source.index('static ', source.index(name) - 25)
    opening = source.index('{', source.index(name, start))
    depth = 1
    end = opening + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


class WebSocketLifecycleTests(unittest.TestCase):
    def test_admission_readiness_failures_and_cleanup(self):
        compiler = shutil.which('cc')
        self.assertIsNotNone(compiler, 'Host C compiler required for callback checks')
        source = (ROOT / 'components/network/bridge_network.c').read_text()
        callbacks = '\n'.join(function(source, name) for name in
                              ['ws_pre_handshake(', 'ws_post_handshake(', 'close_fn('])
        harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define ESP_OK 0
#define ESP_FAIL -1
#define BRIDGE_MESSAGE_MAX 512
#define ESP_LOGI(...) ((void)0)
#define close test_close
typedef int esp_err_t;
typedef struct { void *handle; int fd; const char *uri; } httpd_req_t;
static int ws_nonblocking_send;
#define BRIDGE_WS_TCP_NODELAY 1
#define IPPROTO_TCP 6
#define TCP_NODELAY 1
static int setsockopt(int fd,int proto,int opt,const void *v,size_t n) { return 0; }
static int httpd_sess_set_send_override(void *h,int fd,int fn) { return 0; }
static bool capacity = true;
static int sends, fail_at, additions, removals, closes, last_fd;
static char status[64];
static uint64_t s_last_ws_connect_ms;
static bool clients_has_capacity(void) { return capacity; }
static int httpd_resp_set_status(httpd_req_t *r, const char *s) { strcpy(status,s); return 0; }
static int httpd_resp_sendstr(httpd_req_t *r, const char *s) { return 0; }
static int httpd_req_to_sockfd(httpd_req_t *r) { return r->fd; }
static void bridge_status_format_ready_text(char *s, size_t n) { snprintf(s,n,"ready"); }
static void bridge_status_format_ready_json(char *s, size_t n) { snprintf(s,n,"{}"); }
static int ws_send_connect_frame_async(void *h,int fd,const char *label,char *text,size_t n) {
    ++sends; assert(text[0]); return sends == fail_at ? ESP_FAIL : ESP_OK;
}
static bool clients_try_add(int fd) { ++additions; last_fd=fd; return true; }
static void clients_remove(int fd) { ++removals; last_fd=fd; }
static uint64_t uptime_ms(void) { return 42; }
static int test_close(int fd) { ++closes; assert(fd==last_fd); return 0; }
'''
        assertions = r'''
int main(void) {
    httpd_req_t request = { .handle=(void*)1, .fd=7, .uri="/ws/logs" };
    capacity=false;
    assert(ws_pre_handshake(&request)==ESP_FAIL);
    assert(strcmp(status,"503 Service Unavailable")==0);
    assert(additions==0 && sends==0);
    capacity=true;
    assert(ws_pre_handshake(&request)==ESP_OK);
    assert(ws_post_handshake(&request)==ESP_OK);
    assert(sends==2 && additions==1 && last_fd==7 && s_last_ws_connect_ms==42);
    for(int failure=1;failure<=2;++failure) {
        sends=0; additions=0; fail_at=failure;
        assert(ws_post_handshake(&request)==ESP_FAIL);
        assert(sends==failure && additions==0);
    }
    close_fn(NULL,7);
    assert(removals==1 && closes==1);
    return 0;
}
'''
        with tempfile.TemporaryDirectory() as directory:
            test = Path(directory) / 'lifecycle.c'
            binary = Path(directory) / 'lifecycle'
            test.write_text(harness + callbacks + assertions)
            result = subprocess.run([compiler, '-std=c11', '-Wall', '-Werror', str(test), '-o', str(binary)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(binary)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
