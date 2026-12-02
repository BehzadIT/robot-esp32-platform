"""Compile actual production queue/send/lifecycle functions with deterministic SDK fakes."""
from pathlib import Path
import json
import re
import shutil
import subprocess
import tempfile
import unittest
from test_websocket_lifecycle import function
ROOT = Path(__file__).resolve().parents[1]

class GatewayLogTests(unittest.TestCase):
    def test_pool_generation_and_nonblocking_failures(self):
        source = (ROOT/'components/network/bridge_network.c').read_text()
        types = source[source.index('typedef struct {'):source.index('static httpd_handle_t s_server;')]
        names = ['clients_count_locked(', 'clients_remove(', 'ws_nonblocking_send(',
                 'ws_send_text_frame(', 'ws_broadcast_work(', 'log_dispatch_once(']
        functions = '\n'.join(function(source,n) for n in names)
        start=source.index('void bridge_network_broadcast_text(')
        end=source.index('static esp_err_t healthz_handler',start)
        functions += '\n'+source[start:end]
        harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <errno.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "bridge_network_config.h"
#define CONFIG_UNUSED 0
#define portMAX_DELAY 99
#define pdTRUE 1
#define ESP_OK 0
#define ESP_FAIL -1
#define SHUT_RDWR 2
#define ESP_LOGW(...) ((void)0)
#define HTTPD_WS_TYPE_TEXT 1
#define MSG_DONTWAIT 64
#define HTTPD_SOCK_ERR_FAIL -1
#define xSemaphoreTake(a,b) 1
#define xSemaphoreGive(a) ((void)0)
typedef int esp_err_t;
typedef void *httpd_handle_t;
typedef struct { bool final; int type; uint8_t *payload; size_t len; } httpd_ws_frame_t;
static void *s_server=(void*)1;
static int s_clients_mtx, s_lifecycle_mtx;
static int queue_result, notifications;
static int httpd_queue_work(void *s,void (*cb)(void *),void *arg) { ++notifications; return queue_result; }
static int sends, closes, shutdowns, close_result, send_result=10, send_flags;
static int64_t esp_timer_get_time(void) { static int t; return ++t; }
static void utf8_sanitize(char *s) { (void)s; }
static void bridge_status_set_ws_clients(int n) { (void)n; }
static unsigned char sent_wire[BRIDGE_MESSAGE_MAX+BRIDGE_WS_TEXT_HEADER_MAX];
static size_t sent_length;
static int send(int fd,const void *buf,size_t len,int flags) {
    ++sends; send_flags=flags; memcpy(sent_wire,buf,len); sent_length=len;
    return send_result==10 ? (int)len : send_result;
}
static int httpd_ws_send_frame_async(void *s,int fd,void *f) { ++sends; return send_result<0 ? -1:0; }
static int shutdown(int fd,int how) { assert(how==SHUT_RDWR); ++shutdowns; return 0; }
static int httpd_sess_trigger_close(void *s,int fd) { ++closes; return close_result; }
'''
        assertions=r'''
static void drain_one(void) {
 size_t count=s_count;
 for(int attempts=0;s_count==count && count;++attempts) {
   assert(attempts<BRIDGE_MAX_CLIENTS+1);
   int before=sends; ws_broadcast_work(NULL); assert(sends-before<=1);
 }
}
int main(void) {
 ws_broadcast_t storage[BRIDGE_LOG_SLOTS]; s_slots=storage;
 for(int i=0;i<BRIDGE_MAX_CLIENTS;++i) s_clients[i].fd=-1;
 s_clients[0]=(log_client_t){7,1};
 s_clients[1]=(log_client_t){8,2};
 for(int i=0;i<BRIDGE_LOG_SLOTS+3;++i) bridge_network_broadcast_text("test");
 assert(s_count==8 && s_peak==8 && s_drops==3);
 queue_result=-1; log_dispatch_once();
 assert(!s_drain_pending && s_count==8 && notifications==1);
 queue_result=0; log_dispatch_once(); log_dispatch_once();
 assert(s_drain_pending && notifications==2 && s_count==8);
 /* Reusing fd 7 must not deliver old work to its new owner. */
 s_clients[0].generation=3;
 drain_one(); assert(sends==1 && s_count==7);
 close_result=-1; /* Full HTTPD work queue must not retain a usable partial stream. */
 send_result=-1;
 drain_one(); assert(closes==1 && shutdowns==1 && s_send_errors==1 && s_clients[1].fd==-1);
 while(s_count) drain_one();
 assert(s_count==0 && !s_drain_pending);
 /* Server epoch invalidates admitted work even when fd/generation match. */
 s_clients[0]=(log_client_t){7,3}; send_result=10;
 bridge_network_broadcast_text("old epoch"); ++s_epoch;
 int before=sends; drain_one(); assert(sends==before && s_count==0);
 s_server=NULL; bridge_network_broadcast_text("offline");
 log_dispatch_once(); assert(s_count==0 && !s_drain_pending);
 s_server=(void*)2; bridge_network_broadcast_text("new epoch");
 drain_one(); assert(sends==before+1 && s_count==0);
 send_result=5; assert(ws_nonblocking_send(NULL,7,"0123456789",10,0)<0);
 send_result=0; assert(ws_nonblocking_send(NULL,7,"0123456789",10,0)<0);
 send_result=10; assert(ws_nonblocking_send(NULL,7,"0123456789",10,0)==10);
 assert(send_flags & MSG_DONTWAIT);
 /* The production helper emits exact RFC6455 unmasked FIN/text bytes. */
 assert(ws_send_text_frame(NULL,7,(const uint8_t *)"ready\n",6)==ESP_OK);
 assert(sent_length==8 && sent_wire[0]==0x81 && sent_wire[1]==6);
 assert(memcmp(sent_wire+2,"ready\n",6)==0);
 uint8_t line[511]; memset(line,'x',sizeof(line));
 assert(ws_send_text_frame(NULL,7,line,384)==ESP_OK);
 assert(sent_length==388 && sent_wire[0]==0x81 && sent_wire[1]==126);
 assert(sent_wire[2]==1 && sent_wire[3]==128 && memcmp(sent_wire+4,line,384)==0);
 assert(ws_send_text_frame(NULL,7,line,511)==ESP_OK);
 assert(sent_length==515 && sent_wire[2]==1 && sent_wire[3]==255);
 int old_sends=sends;
 assert(ws_send_text_frame(NULL,7,line,512)!=ESP_OK && sends==old_sends);
 send_result=5;
 assert(ws_send_text_frame(NULL,7,(const uint8_t *)"ready\n",6)!=ESP_OK);
 return 0;
}
'''
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'test.c'; p.write_text(harness+types+functions+assertions)
            result=subprocess.run([shutil.which('cc'),'-std=c11','-D_POSIX_C_SOURCE=200809L','-I',str(ROOT/'components/network/include'),str(p),'-o',str(Path(d)/'test')],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            result=subprocess.run([str(Path(d)/'test')],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)

    def test_health_schema_values_and_maximum_width_without_truncation(self):
        """Use actual network handler and status formatter; parse emitted HTTP JSON."""
        source = (ROOT/'components/network/bridge_network.c').read_text()
        status = (ROOT/'components/diagnostics/bridge_status.c').read_text()
        types = source[source.index('typedef struct {'):source.index('static httpd_handle_t s_server;')]
        # Public non-static formatter is extracted with the same balanced body parser.
        def public_function(text, name):
            at = text.index(name)
            opening = text.index('{', at)
            depth, end = 1, opening+1
            # Braces in JSON string/character literals are not C block delimiters.
            tokens = re.finditer(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{}]''', text[opening+1:])
            for token in tokens:
                value=token.group()
                if value=='{': depth+=1
                elif value=='}': depth-=1
                if depth==0:
                    end=opening+1+token.end()
                    break
            return text[text.rfind('\n', 0, at)+1:end]
        formatter = public_function(status, 'bridge_status_format_health_json(')
        state_string = public_function(status, 'bridge_status_wifi_state_string(')
        harness = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include "bridge_network_config.h"
#include "bridge_status.h"
#define portMAX_DELAY 99
#define ESP_OK 0
#define ESP_FAIL -1
#define xSemaphoreTake(a,b) 1
#define xSemaphoreGive(a) ((void)0)
typedef int esp_err_t;
typedef struct { int unused; } httpd_req_t;
static int s_clients_mtx;
static bool uart_seen;
#define MALLOC_CAP_8BIT 1
static size_t heap_caps_get_free_size(int caps) { assert(caps==1); return 12345; }
static size_t heap_caps_get_minimum_free_size(int caps) { return 6789; }
static size_t heap_caps_get_largest_free_block(int caps) { return 4321; }
static unsigned uxTaskGetStackHighWaterMark(void *task) { assert(task==NULL); return 2048; }

static void bridge_status_snapshot(bridge_status_snapshot_t *s) {
    memset(s,0,sizeof(*s));
    s->wifi_state=BRIDGE_WIFI_STATE_ONLINE;
    strcpy(s->ip,"255.255.255.255"); strcpy(s->ws_path,"/ws/logs");
    s->ws_clients=4; s->uart_seen_since_boot=uart_seen;
    s->last_uart_line_seen=uart_seen;
    s->uptime_ms=UINT64_MAX; s->last_uart_line_age_ms=UINT64_MAX;
    s->dropped_lines=UINT32_MAX;
    s->truncated_lines=UINT32_MAX; s->uart_fifo_overflows=UINT32_MAX;
    s->uart_buffer_full_events=UINT32_MAX; s->uart_frame_errors=UINT32_MAX;
    s->uart_parity_errors=UINT32_MAX;
}
static int httpd_resp_set_type(httpd_req_t *r,const char *type) {
    assert(strcmp(type,"application/json")==0); return 0;
}
static int httpd_resp_sendstr(httpd_req_t *r,const char *json) {
    assert(strlen(json)<BRIDGE_HEALTH_MAX); puts(json); return 0;
}
'''
        # Header declares snapshot externally; fake implements that exact public seam.
        harness = harness.replace('static void bridge_status_snapshot(', 'void bridge_status_snapshot(')
        main = r'''
int main(void) {
    for(int i=0;i<BRIDGE_MAX_CLIENTS;++i) s_clients[i]=(log_client_t){i+7,i+1};
    s_drops=UINT32_MAX; s_send_errors=UINT32_MAX; s_count=8; s_peak=8;
    s_callback_max_us=UINT64_MAX; s_send_max_us=UINT64_MAX;
    s_cleanup_max_us=UINT64_MAX; s_close_notify_errors=UINT32_MAX;
    s_send_short=UINT32_MAX; s_send_zero=UINT32_MAX;
    s_send_negative=UINT32_MAX; s_send_errno=2147483647;
    httpd_req_t request={0};
    assert(healthz_handler(&request)==ESP_OK);
    uart_seen=true;
    assert(healthz_handler(&request)==ESP_OK);
    return 0;
}
'''
        code = (harness+types+state_string+formatter+
                function(source,'clients_count_locked(')+
                public_function(source,'healthz_handler(')+main)
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'health.c'; path.write_text(code)
            binary=Path(d)/'health'
            result=subprocess.run([shutil.which('cc'),'-std=c11','-I',str(ROOT/'components/network/include'),
                '-I',str(ROOT/'components/diagnostics/include'),str(path),'-o',str(binary)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            result=subprocess.run([str(binary)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
        records=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual(len(records),2)
        expected={'status':'ok','wifi_state':'online','ip':'255.255.255.255',
                  'ws_path':'/ws/logs','ws_clients':4,'ws_log_clients':4,
                  'uptime_ms':2**64-1,
                  'dropped_lines':2**32-1,'truncated_lines':2**32-1,
                  'uart_fifo_overflows':2**32-1,'uart_buffer_full_events':2**32-1,
                  'uart_frame_errors':2**32-1,'uart_parity_errors':2**32-1,
                  'log_drops':2**32-1,
                  'log_send_errors':2**32-1,'log_slots':8,'log_slots_peak':8,
                  'log_callback_max_us':2**64-1,'log_send_max_us':2**64-1,
                  'log_cleanup_max_us':2**64-1,'log_close_notify_errors':2**32-1,
                  'log_send_short':2**32-1,'log_send_zero':2**32-1,
                  'log_send_negative':2**32-1,'log_send_errno':2147483647,
                  'heap_free_bytes':12345,'heap_min_free_bytes':6789,
                  'heap_largest_free_bytes':4321,'httpd_stack_free_bytes':2048}
        for seen,record in zip((False,True),records):
            self.assertEqual(record,dict(expected,uart_seen_since_boot=seen,
                             last_uart_line_age_ms=2**64-1 if seen else None))

    def test_finite_fixture_timer_cadence_independent_of_scheduler_tick(self):
        source=(ROOT/'components/network/bridge_network.c').read_text()
        fixture=source[source.index('static esp_timer_handle_t s_fixture_timer;'):
                       source.index('\n#endif',source.index('static esp_timer_handle_t s_fixture_timer;'))]
        harness=r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "bridge_network_config.h"
#define CONFIG_BRIDGE_LOG_TEST_LINES 3
#define CONFIG_BRIDGE_LOG_TEST_START_DELAY_MS 2000
#define portMAX_DELAY 99
#define pdTRUE 1
#define pdMS_TO_TICKS(ms) ((ms)/10) /* Production100Hz tick. */
#define xSemaphoreTake(a,b) 1
#define xSemaphoreGive(a) ((void)0)
#define ESP_ERROR_CHECK(call) assert((call)==0)
#define ESP_LOGI(...) ((void)0)
static int64_t esp_timer_get_time(void) { static int t; return ++t; }
typedef void *esp_timer_handle_t;
typedef void *TaskHandle_t;
typedef struct { void (*callback)(void *); const char *name; bool skip_unhandled_events; } esp_timer_create_args_t;
static void (*callback)(void *);
static int lines, stopped, notified, deleted, task_deleted;
static void *s_server=(void*)1;
static int s_clients_mtx;
static unsigned clients_count_locked(void) { return 2; }
static void vTaskDelay(int ticks) { assert(ticks==200); }
static void *xTaskGetCurrentTaskHandle(void) { return (void*)2; }
static int esp_timer_create(const esp_timer_create_args_t *args,esp_timer_handle_t *out) {
 assert(!args->skip_unhandled_events); callback=args->callback; *out=(void*)3; return 0;
}
static int esp_timer_start_periodic(esp_timer_handle_t timer,uint64_t us) {
 assert(timer==(void*)3 && us==1000000ULL/CONFIG_BRIDGE_LOG_TEST_HZ); return 0;
}
static int esp_timer_stop(esp_timer_handle_t timer) { ++stopped; return 0; }
static void xTaskNotifyGive(TaskHandle_t task) { assert(task==(void*)2); ++notified; }
static int ulTaskNotifyTake(int clear,int timeout) {
 for(int i=0;i<3;++i) callback(NULL);
 assert(stopped==1 && notified==1); return 1;
}
static int esp_timer_delete(esp_timer_handle_t timer) { ++deleted; return 0; }
static void vTaskDelete(void *task) { ++task_deleted; }
static void bridge_network_broadcast_text(const char *line) {
 assert(strlen(line)==384 && line[383]=='\n');
 char prefix[64]; snprintf(prefix,sizeof(prefix),"[bridge][US-008-test] %06u ",lines);
 assert(strncmp(line,prefix,strlen(prefix))==0); ++lines;
}
'''
        main=r'''
int main(void) {
 log_fixture_task(NULL);
 assert(lines==3 && stopped==1 && notified==1 && deleted==1 && task_deleted==1);
 assert(s_fixture_timer==NULL); return 0;
}
'''
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'fixture.c'; path.write_text(harness+fixture+main)
            for hz in (10,1000):
                binary=Path(d)/f'fixture{hz}'
                r=subprocess.run([shutil.which('cc'),'-std=c11',f'-DCONFIG_BRIDGE_LOG_TEST_HZ={hz}',
                    '-I',str(ROOT/'components/network/include'),str(path),'-o',str(binary)],capture_output=True,text=True)
                self.assertEqual(r.returncode,0,r.stderr)
                r=subprocess.run([str(binary)],capture_output=True,text=True)
                self.assertEqual(r.returncode,0,r.stderr)
