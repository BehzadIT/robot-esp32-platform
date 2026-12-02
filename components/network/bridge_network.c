#include "bridge_network.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/tcp.h>
#include <stdatomic.h>
#include <errno.h>
#include "bridge_network_config.h"
#include "freertos/task.h"

#include "bridge_status.h"
#include "esp_event.h"
#include "esp_heap_caps.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

#define WIFI_SSID   "BIZI-HOME-24"
#define WIFI_PASS   "AUxHHs7#2V3DZwuVwkK5"

static const char *TAG = "BRIDGE_NET";

typedef struct {
    int fd;
    uint32_t generation;
} log_client_t;
typedef struct {
    char payload[BRIDGE_MESSAGE_MAX];
    log_client_t recipients[BRIDGE_MAX_CLIENTS];
    uint32_t epoch;
    size_t next_recipient;
} ws_broadcast_t;
static ws_broadcast_t *s_slots;
_Static_assert(sizeof(ws_broadcast_t)*BRIDGE_LOG_SLOTS <= BRIDGE_LOG_STORAGE_MAX, "network pool exceeds contract");
#ifdef CONFIG_HTTPD_QUEUE_WORK_BLOCKING
#error "US-008 requires nonblocking work admission"
#endif
static size_t s_head, s_count, s_peak;
static bool s_drain_pending;
static uint32_t s_epoch, s_generation, s_send_errors;
static _Atomic uint32_t s_drops;
static uint64_t s_callback_max_us, s_send_max_us, s_cleanup_max_us;
static uint32_t s_close_notify_errors;
static _Atomic uint32_t s_send_short, s_send_zero, s_send_negative;
static _Atomic int s_send_errno;
static log_client_t s_clients[BRIDGE_MAX_CLIENTS];

static httpd_handle_t s_server;
static esp_netif_t *s_sta_netif;
static SemaphoreHandle_t s_clients_mtx;
/* Protect HTTPD handle lifetime during notification, never held by producers. */
static SemaphoreHandle_t s_lifecycle_mtx;

static bool s_have_ip;
static esp_ip4_addr_t s_ip_addr;
static uint64_t s_last_got_ip_ms;
static uint64_t s_last_ws_connect_ms;

static uint64_t uptime_ms(void)
{
    return (uint64_t)(esp_timer_get_time() / 1000ULL);
}

static void utf8_sanitize(char *s)
{
    uint8_t *p = (uint8_t *)s;
    size_t out = 0;

    for (size_t i = 0; s[i]; ) {
        uint8_t c = p[i];
        if (c < 0x80) {
            p[out++] = c;
            i++;
        } else if ((c & 0xE0) == 0xC0 &&
                   (p[i + 1] & 0xC0) == 0x80) {
            p[out++] = p[i++];
            p[out++] = p[i++];
        } else if ((c & 0xF0) == 0xE0 &&
                   (p[i + 1] & 0xC0) == 0x80 &&
                   p[i + 1] && (p[i + 2] & 0xC0) == 0x80) {
            p[out++] = p[i++];
            p[out++] = p[i++];
            p[out++] = p[i++];
        } else {
            p[out++] = '?';
            i++;
        }
    }

    p[out] = '\0';
}

static void clients_init(void)
{
    for (int i = 0; i < BRIDGE_MAX_CLIENTS; ++i) {
        s_clients[i].fd = -1;
    }
    bridge_status_set_ws_clients(0);
}

static uint32_t clients_count_locked(void)
{
    uint32_t count = 0;

    for (int i = 0; i < BRIDGE_MAX_CLIENTS; ++i) {
        if (s_clients[i].fd >= 0) {
            ++count;
        }
    }

    return count;
}

static bool clients_has_capacity(void)
{
    bool has_capacity = false;

    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    for (int i = 0; i < BRIDGE_MAX_CLIENTS; ++i) {
        if (s_clients[i].fd < 0) {
            has_capacity = true;
            break;
        }
    }
    xSemaphoreGive(s_clients_mtx);

    return has_capacity;
}

static bool clients_try_add(int fd)
{
    bool added = false;

    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    for (int i = 0; i < BRIDGE_MAX_CLIENTS; ++i) {
        if (s_clients[i].fd < 0) {
            s_clients[i] = (log_client_t){fd, ++s_generation};
            added = true;
            break;
        }
    }
    uint32_t count=clients_count_locked();
    xSemaphoreGive(s_clients_mtx);
    bridge_status_set_ws_clients(count);

    return added;
}

static void clients_remove(int fd)
{
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    for (int i = 0; i < BRIDGE_MAX_CLIENTS; ++i) {
        if (s_clients[i].fd == fd) {
            s_clients[i].fd = -1;
            break;
        }
    }
    uint32_t count=clients_count_locked();
    xSemaphoreGive(s_clients_mtx);
    bridge_status_set_ws_clients(count);
}

static const char *wifi_reason_string(uint8_t reason)
{
    switch ((wifi_err_reason_t)reason) {
    case WIFI_REASON_BEACON_TIMEOUT:
        return "beacon_timeout";
    case WIFI_REASON_ASSOC_COMEBACK_TIME_TOO_LONG:
        return "assoc_comeback_time_too_long";
    case WIFI_REASON_NO_AP_FOUND:
        return "no_ap_found";
    case WIFI_REASON_AUTH_FAIL:
        return "auth_fail";
    case WIFI_REASON_ASSOC_FAIL:
        return "assoc_fail";
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
        return "handshake_timeout";
    default:
        return "unknown";
    }
}

static void close_fn(void *ctx, int sockfd)
{
    clients_remove(sockfd);
    ESP_LOGI(TAG, "WS client disconnected fd=%d", sockfd);
    // A custom HTTP-server close callback owns closing the underlying socket.
    close(sockfd);
}

/* A partial frame cannot be retried: the peer may already have its header. */
static int ws_nonblocking_send(httpd_handle_t hd, int fd, const char *buf,
                               size_t len, int flags)
{
    (void)hd;
#if CONFIG_BRIDGE_LOG_TEST_FAIL_SEND_AT > 0
    static unsigned test_attempt;
    if (++test_attempt==CONFIG_BRIDGE_LOG_TEST_FAIL_SEND_AT)
        return HTTPD_SOCK_ERR_FAIL;
#endif
    int sent = send(fd, buf, len, flags | MSG_DONTWAIT);
    if(sent==(int)len && sent>0) return sent;
    if(sent<0) { ++s_send_negative; s_send_errno=errno; }
    else if(sent==0) ++s_send_zero;
    else ++s_send_short;
    return HTTPD_SOCK_ERR_FAIL;
}

/* RFC 6455 server text frames are unmasked. Coalesce header and payload:
 * two separate SDK sends consume scarce lwIP segments even at low log rates.
 * One bounded complete-write-or-error attempt retains ownership on failure. */
static esp_err_t ws_send_text_frame(httpd_handle_t server, int fd,
                                    const uint8_t *payload, size_t length)
{
    if(length>=BRIDGE_MESSAGE_MAX) return ESP_FAIL;
    uint8_t wire[BRIDGE_MESSAGE_MAX+BRIDGE_WS_TEXT_HEADER_MAX];
    size_t header=length<=125 ? 2 : BRIDGE_WS_TEXT_HEADER_MAX;
    wire[0]=0x81;
    if(header==2) wire[1]=(uint8_t)length;
    else {
        wire[1]=126;
        wire[2]=(uint8_t)(length>>8);
        wire[3]=(uint8_t)length;
    }
    memcpy(wire+header,payload,length);
    return ws_nonblocking_send(server,fd,(const char *)wire,header+length,0)==
           (int)(header+length) ? ESP_OK : ESP_FAIL;
}

static void ws_broadcast_work(void *arg)
{
    (void)arg;
    uint64_t started = esp_timer_get_time();
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    ws_broadcast_t *work = s_count ? &s_slots[s_head] : NULL;
    httpd_handle_t server = s_server;
    xSemaphoreGive(s_clients_mtx);
    if (work && server) {
        utf8_sanitize(work->payload);
        httpd_ws_frame_t frame = {.final=true, .type=HTTPD_WS_TYPE_TEXT,
            .payload=(uint8_t *)work->payload, .len=strlen(work->payload)};
        while(work->next_recipient<BRIDGE_MAX_CLIENTS) {
            log_client_t target = work->recipients[work->next_recipient++];
            bool valid = false;
            xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
            for (size_t j=0; j<BRIDGE_MAX_CLIENTS; ++j) {
                if (target.fd >= 0 && work->epoch == s_epoch &&
                    s_clients[j].fd == target.fd &&
                    s_clients[j].generation == target.generation) valid = true;
            }
            xSemaphoreGive(s_clients_mtx);
            if (!valid) continue;
            uint64_t send_started=esp_timer_get_time();
            esp_err_t send_result=ws_send_text_frame(server, target.fd, frame.payload, frame.len);
            uint64_t send_us=esp_timer_get_time()-send_started;
            xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
            if(send_us>s_send_max_us) s_send_max_us=send_us;
            xSemaphoreGive(s_clients_mtx);
            if (send_result != ESP_OK) {
                uint64_t cleanup_started=esp_timer_get_time();
                xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
                ++s_send_errors;
                xSemaphoreGive(s_clients_mtx);
                clients_remove(target.fd);
                /* A queued close can fail when HTTPD work admission is full.
                 * Shutdown invalidates the partial-frame stream immediately;
                 * HTTPD retains descriptor ownership and reaps EOF even if
                 * close notification cannot be queued. Never close() here:
                 * that could allow descriptor reuse before HTTPD cleanup. */
                shutdown(target.fd, SHUT_RDWR);
                esp_err_t close_err=httpd_sess_trigger_close(server, target.fd);
                uint64_t cleanup_us=esp_timer_get_time()-cleanup_started;
                xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
                if (close_err!=ESP_OK) ++s_close_notify_errors;
                if(cleanup_us>s_cleanup_max_us) s_cleanup_max_us=cleanup_us;
                xSemaphoreGive(s_clients_mtx);
            }
            /* Return to HTTPD after one actual recipient, even on failure. */
            break;
        }
    }
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    if (work && (!server || work->next_recipient==BRIDGE_MAX_CLIENTS)) {
        s_head=(s_head+1)%BRIDGE_LOG_SLOTS; --s_count;
    }
    s_drain_pending=false;
    uint64_t elapsed=esp_timer_get_time()-started;
    if (elapsed>s_callback_max_us) s_callback_max_us=elapsed;
    xSemaphoreGive(s_clients_mtx);
}

/* The single dispatcher retries failed work notification at a finite cadence.
 * Shutdown first withdraws the handle, then joins HTTPD before pool reuse. */
static void log_dispatch_once(void)
{
    xSemaphoreTake(s_lifecycle_mtx, portMAX_DELAY);
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    httpd_handle_t server=NULL;
    if (s_server && s_count && !s_drain_pending) {
        server=s_server;
        s_drain_pending=true;
    }
    xSemaphoreGive(s_clients_mtx);
    /* SDK notification uses a control socket; never hold the registry lock
     * across it. Lifecycle lock keeps server alive until admission returns. */
    if(server && httpd_queue_work(server, ws_broadcast_work, NULL)!=ESP_OK) {
        xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
        s_drain_pending=false;
        xSemaphoreGive(s_clients_mtx);
    }
    xSemaphoreGive(s_lifecycle_mtx);
}

static void log_dispatch_task(void *arg)
{
    (void)arg;
    for (;;) {
        log_dispatch_once();
        vTaskDelay(pdMS_TO_TICKS(BRIDGE_LOG_WAKE_MS));
    }
}

void bridge_network_broadcast_text(const char *text)
{
    if (!text || !text[0]) return;
    size_t text_len=strnlen(text, BRIDGE_MESSAGE_MAX-1);
    /* Zero-wait admission: producers never wait on network work. */
    if (xSemaphoreTake(s_clients_mtx, 0)!=pdTRUE) {
        atomic_fetch_add(&s_drops, 1);
        return;
    }
    if (s_server && clients_count_locked()) {
        if (s_count==BRIDGE_LOG_SLOTS) ++s_drops;
        else {
            ws_broadcast_t *slot=&s_slots[(s_head+s_count)%BRIDGE_LOG_SLOTS];
            memcpy(slot->payload,text,text_len);
            slot->payload[text_len]=0;
            memcpy(slot->recipients,s_clients,sizeof(s_clients));
            slot->epoch=s_epoch;
            slot->next_recipient=0;
            if (++s_count>s_peak) s_peak=s_count;
        }
    }
    xSemaphoreGive(s_clients_mtx);
}

static esp_err_t healthz_handler(httpd_req_t *req)
{
    char json[BRIDGE_HEALTH_MAX];

    bridge_status_format_health_json(json, sizeof(json));
    size_t n=strlen(json);
    struct {
        uint64_t s_drops;
        uint64_t s_send_errors;
        uint64_t s_count;
        uint64_t s_peak;
        uint64_t s_callback_max_us;
        uint64_t s_send_max_us;
        uint64_t s_cleanup_max_us;
        uint64_t s_close_notify_errors;
        uint64_t s_send_short;
        uint64_t s_send_zero;
        uint64_t s_send_negative;
        int s_send_errno;
        unsigned clients;
    } h;
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    h.s_drops=s_drops;
    h.s_send_errors=s_send_errors;
    h.s_count=s_count;
    h.s_peak=s_peak;
    h.s_callback_max_us=s_callback_max_us;
    h.s_send_max_us=s_send_max_us;
    h.s_cleanup_max_us=s_cleanup_max_us;
    h.s_close_notify_errors=s_close_notify_errors;
    h.s_send_short=s_send_short;
    h.s_send_zero=s_send_zero;
    h.s_send_negative=s_send_negative;
    h.s_send_errno=s_send_errno;
    h.clients=clients_count_locked();
    xSemaphoreGive(s_clients_mtx);
    if(n && json[n-1]=='}') snprintf(json+n-1,sizeof(json)-n+1,
        ",\"ws_log_clients\":%u,"
        "\"log_drops\":%lu,\"log_send_errors\":%lu,"
        "\"log_slots\":%u,\"log_slots_peak\":%u,\"log_callback_max_us\":%llu,"
        "\"log_send_max_us\":%llu,\"log_cleanup_max_us\":%llu,\"log_close_notify_errors\":%lu,"
        "\"log_send_short\":%lu,\"log_send_zero\":%lu,\"log_send_negative\":%lu,\"log_send_errno\":%d,"
        "\"heap_free_bytes\":%u,\"heap_min_free_bytes\":%u,\"heap_largest_free_bytes\":%u,"
        "\"httpd_stack_free_bytes\":%u}",
        (unsigned)h.clients,(unsigned long)h.s_drops,(unsigned long)h.s_send_errors,
        (unsigned)h.s_count,(unsigned)h.s_peak,(unsigned long long)h.s_callback_max_us,
        (unsigned long long)h.s_send_max_us,(unsigned long long)h.s_cleanup_max_us,
        (unsigned long)h.s_close_notify_errors,(unsigned long)h.s_send_short,
        (unsigned long)h.s_send_zero,(unsigned long)h.s_send_negative,(int)h.s_send_errno,
        (unsigned)heap_caps_get_free_size(MALLOC_CAP_8BIT),
        (unsigned)heap_caps_get_minimum_free_size(MALLOC_CAP_8BIT),
        (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_8BIT),
        (unsigned)uxTaskGetStackHighWaterMark(NULL));
    httpd_resp_set_type(req, "application/json");
    return httpd_resp_sendstr(req, json);
}

static esp_err_t ws_send_connect_frame_async(httpd_handle_t server,
                                             int fd,
                                             const char *label,
                                             char *text,
                                             size_t buffer_len)
{
    httpd_ws_frame_t frame = {0};

    if (!text || !text[0] || buffer_len == 0) {
        return ESP_OK;
    }

    if (text[strlen(text) - 1] != '\n') {
        strlcat(text, "\n", buffer_len);
    }
    utf8_sanitize(text);

    frame.final = true;
    frame.fragmented = false;
    frame.type = HTTPD_WS_TYPE_TEXT;
    frame.payload = (uint8_t *)text;
    frame.len = strlen(text);

    esp_err_t send_err = ws_send_text_frame(server, fd, frame.payload, frame.len);
    ESP_LOGI(TAG, "WS connect send fd=%d label=%s err=%s", fd, label, esp_err_to_name(send_err));
    return send_err;
}

static esp_err_t ws_pre_handshake(httpd_req_t *req)
{
    // Reject before HTTP 101; after upgrade an HTTP error response is invalid.
    if (!clients_has_capacity()) {
        httpd_resp_set_status(req, "503 Service Unavailable");
        httpd_resp_sendstr(req, "bridge client limit reached");
        return ESP_FAIL;
    }
    return ESP_OK;
}

static esp_err_t ws_post_handshake(httpd_req_t *req)
{
    char ready_text[BRIDGE_MESSAGE_MAX];
    char ready_json[BRIDGE_MESSAGE_MAX];
    int fd = httpd_req_to_sockfd(req);

    /* Coalesced frames retain configurable immediate delivery policy. */
    int nodelay=BRIDGE_WS_TCP_NODELAY;
    if(setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay))!=0)
        return ESP_FAIL;
    if (httpd_sess_set_send_override(req->handle, fd, ws_nonblocking_send)!=ESP_OK)
        return ESP_FAIL;

    /* IDF 6 skips the URI handler during upgrade. This callback runs on the
     * server task after the socket becomes a WebSocket; no timer is needed.
     * Despite its name, send_frame_async sends before returning, so these
     * stack buffers remain valid for the duration of both sends. */
    bridge_status_format_ready_text(ready_text, sizeof(ready_text));
    if (ws_send_connect_frame_async(req->handle, fd, "ready_text", ready_text,
                                    sizeof(ready_text)) != ESP_OK) {
        return ESP_FAIL;
    }
    bridge_status_format_ready_json(ready_json, sizeof(ready_json));
    if (ws_send_connect_frame_async(req->handle, fd, "ready_json", ready_json,
                                    sizeof(ready_json)) != ESP_OK) {
        return ESP_FAIL;
    }
    // The server serializes pre/post callbacks, so admission cannot race here.
    if (!clients_try_add(fd)) {
        return ESP_FAIL;
    }
    s_last_ws_connect_ms = uptime_ms();
    ESP_LOGI(TAG, "WS client connected fd=%d", fd);
    return ESP_OK;
}

static esp_err_t ws_handler(httpd_req_t *req)
{
    httpd_ws_frame_t frame = {0};
    frame.type = HTTPD_WS_TYPE_TEXT;
    if (httpd_ws_recv_frame(req, &frame, 0) != ESP_OK) {
        return ESP_FAIL;
    }

    if (frame.len) {
        frame.payload = malloc(frame.len);
        if (frame.payload) {
            httpd_ws_recv_frame(req, &frame, frame.len);
            free(frame.payload);
        }
    }

    return ESP_OK;
}

static httpd_handle_t start_webserver(void)
{
    httpd_config_t cfg = HTTPD_DEFAULT_CONFIG();
    httpd_handle_t hd = NULL;

    cfg.stack_size=BRIDGE_HTTPD_STACK_BYTES;
    cfg.max_open_sockets = BRIDGE_HTTPD_SOCKET_BUDGET;
    cfg.lru_purge_enable = false;
    cfg.keep_alive_enable = true;
    cfg.keep_alive_idle = 5;
    cfg.keep_alive_interval = 5;
    cfg.keep_alive_count = 3;
    cfg.close_fn = close_fn;

    if (httpd_start(&hd, &cfg) != ESP_OK) {
        return NULL;
    }

    static httpd_uri_t ws = {
        .uri = BRIDGE_WS_PATH,
        .method = HTTP_GET,
        .handler = ws_handler,
        .is_websocket = true,
        .ws_pre_handshake_cb = ws_pre_handshake,
        .ws_post_handshake_cb = ws_post_handshake,
    };
    static httpd_uri_t healthz = {
        .uri = "/healthz",
        .method = HTTP_GET,
        .handler = healthz_handler,
    };

    httpd_register_uri_handler(hd, &ws);
    httpd_register_uri_handler(hd, &healthz);
    return hd;
}

static void stop_webserver(void)
{
    xSemaphoreTake(s_lifecycle_mtx, portMAX_DELAY);
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    httpd_handle_t previous=s_server;
    s_server=NULL;
    ++s_epoch;
    xSemaphoreGive(s_clients_mtx);
    if(previous) httpd_stop(previous);
    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    s_count=0; s_head=0; s_drain_pending=false;
    xSemaphoreGive(s_clients_mtx);

    xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
    clients_init();
    xSemaphoreGive(s_clients_mtx);
    xSemaphoreGive(s_lifecycle_mtx);
}

static void set_status_ip(const esp_ip4_addr_t *ip)
{
    char ip_string[BRIDGE_STATUS_IP_MAX];

    snprintf(
        ip_string,
        sizeof(ip_string),
        IPSTR,
        IP2STR(ip)
    );
    bridge_status_set_ip_string(ip_string);
}

static void on_wifi_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    (void)data;

    if (base != WIFI_EVENT) {
        return;
    }

    if (id == WIFI_EVENT_STA_START) {
        bridge_status_set_wifi_state(BRIDGE_WIFI_STATE_CONNECTING);
        ESP_LOGI(TAG, "Wi-Fi started, connecting...");
        esp_wifi_connect();
        return;
    }

    if (id == WIFI_EVENT_STA_CONNECTED) {
        bridge_status_set_wifi_state(BRIDGE_WIFI_STATE_WAITING_IP);
        ESP_LOGI(TAG, "Wi-Fi connected, waiting for IP...");
        return;
    }

    if (id == WIFI_EVENT_STA_BEACON_TIMEOUT) {
        bridge_status_snapshot_t snapshot = {0};
        bridge_status_snapshot(&snapshot);
        ESP_LOGW(
            TAG,
            "Wi-Fi beacon timeout ws_clients=%lu uptime_ms=%llu online_ms=%llu since_ws_ms=%llu",
            (unsigned long)snapshot.ws_clients,
            (unsigned long long)uptime_ms(),
            (unsigned long long)(s_last_got_ip_ms ? (uptime_ms() - s_last_got_ip_ms) : 0),
            (unsigned long long)(s_last_ws_connect_ms ? (uptime_ms() - s_last_ws_connect_ms) : 0)
        );
        return;
    }

    if (id == WIFI_EVENT_STA_DISCONNECTED) {
        wifi_event_sta_disconnected_t *event = data;
        bridge_status_snapshot_t snapshot = {0};
        bridge_status_snapshot(&snapshot);
        /*
         * ESP-IDF clears TCP state on station disconnect. Rebuilding the HTTP
         * server avoids keeping sockets around in a wrong state after Wi-Fi loss.
         */
        s_have_ip = false;
        memset(&s_ip_addr, 0, sizeof(s_ip_addr));
        bridge_status_set_wifi_state(BRIDGE_WIFI_STATE_RECOVERING);
        bridge_status_clear_ip();
        stop_webserver();
        ESP_LOGW(
            TAG,
            "Wi-Fi disconnected reason=%u(%s) rssi=%d ws_clients=%lu uptime_ms=%llu online_ms=%llu since_ws_ms=%llu, retrying...",
            event ? event->reason : 0,
            event ? wifi_reason_string(event->reason) : "unknown",
            event ? event->rssi : 0,
            (unsigned long)snapshot.ws_clients,
            (unsigned long long)uptime_ms(),
            (unsigned long long)(s_last_got_ip_ms ? (uptime_ms() - s_last_got_ip_ms) : 0),
            (unsigned long long)(s_last_ws_connect_ms ? (uptime_ms() - s_last_ws_connect_ms) : 0)
        );
        esp_wifi_connect();
    }
}

static void on_ip_event(void *arg, esp_event_base_t base, int32_t id, void *data)
{
    (void)arg;
    (void)base;

    if (id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *event = data;
        bool ip_changed = !s_have_ip ||
                          event->ip_changed ||
                          s_ip_addr.addr != event->ip_info.ip.addr;

        s_have_ip = true;
        s_ip_addr = event->ip_info.ip;
        s_last_got_ip_ms = uptime_ms();
        bridge_status_set_wifi_state(BRIDGE_WIFI_STATE_ONLINE);
        set_status_ip(&event->ip_info.ip);

        /*
         * A changed IP invalidates socket identity for clients, so rebuild the
         * HTTP server rather than trying to preserve old sockets.
         */
        if (ip_changed) {
            stop_webserver();
        }

        if (!s_server) {
            httpd_handle_t started=start_webserver();
            xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
            s_server=started;
            xSemaphoreGive(s_clients_mtx);
        }

        ESP_LOGI(
            TAG,
            "Bridge ready ip=" IPSTR " ws=ws://" IPSTR "%s",
            IP2STR(&event->ip_info.ip),
            IP2STR(&event->ip_info.ip),
            BRIDGE_WS_PATH
        );
    }
}

#if CONFIG_BRIDGE_LOG_TEST_HZ > 0
/* Fixture uses microsecond timers independent of the production scheduler tick.
 * Timer callback only formats one fixed line and tries zero-wait admission. */
static esp_timer_handle_t s_fixture_timer;
static TaskHandle_t s_fixture_owner;
static unsigned s_fixture_line;
static int64_t s_fixture_started_us, s_fixture_ended_us;

static void log_fixture_tick(void *arg)
{
    (void)arg;
    char line[BRIDGE_LOG_TEST_LINE_BYTES+1];
    int prefix=snprintf(line,sizeof(line),"[bridge][US-008-test] %06u ",s_fixture_line);
    memset(line+prefix,'x',BRIDGE_LOG_TEST_LINE_BYTES-prefix-1);
    line[BRIDGE_LOG_TEST_LINE_BYTES-1]='\n';
    line[BRIDGE_LOG_TEST_LINE_BYTES]=0;
    bridge_network_broadcast_text(line);
    if(++s_fixture_line==CONFIG_BRIDGE_LOG_TEST_LINES) {
        s_fixture_ended_us=esp_timer_get_time();
        ESP_ERROR_CHECK(esp_timer_stop(s_fixture_timer));
        xTaskNotifyGive(s_fixture_owner);
    }
}

static void log_fixture_task(void *arg)
{
    (void)arg;
    for (;;) {
        xSemaphoreTake(s_clients_mtx, portMAX_DELAY);
        bool ready=s_server && clients_count_locked()>=2;
        xSemaphoreGive(s_clients_mtx);
        if(ready) break;
        vTaskDelay(pdMS_TO_TICKS(BRIDGE_LOG_WAKE_MS));
    }
    vTaskDelay(pdMS_TO_TICKS(CONFIG_BRIDGE_LOG_TEST_START_DELAY_MS));
    s_fixture_owner=xTaskGetCurrentTaskHandle();
    esp_timer_create_args_t timer={
        .callback=log_fixture_tick,
        .name="log_fixture",
        .skip_unhandled_events=false,
    };
    ESP_ERROR_CHECK(esp_timer_create(&timer,&s_fixture_timer));
    s_fixture_started_us=esp_timer_get_time();
    ESP_ERROR_CHECK(esp_timer_start_periodic(s_fixture_timer,
                    BRIDGE_MICROSECONDS_PER_SECOND/CONFIG_BRIDGE_LOG_TEST_HZ));
    ulTaskNotifyTake(pdTRUE,portMAX_DELAY);
    ESP_ERROR_CHECK(esp_timer_delete(s_fixture_timer));
    s_fixture_timer=NULL;
    ESP_LOGI(TAG,"US-008 fixture complete lines=%u elapsed_us=%lld",
             s_fixture_line,(long long)(s_fixture_ended_us-s_fixture_started_us));
    vTaskDelete(NULL);
}
#endif

void bridge_network_start(void)
{
    /* SDK websocket failure warnings use synchronous console output. Health
     * counters retain these expected best-effort failures without delaying
     * the bounded HTTPD callback on UART logging. Keep SDK errors visible. */
    esp_log_level_set("httpd_ws", BRIDGE_WS_SDK_LOG_LEVEL);
    bridge_status_init(BRIDGE_WS_PATH);
    s_slots=calloc(BRIDGE_LOG_SLOTS,sizeof(*s_slots));
    configASSERT(s_slots);
    s_lifecycle_mtx=xSemaphoreCreateMutex();
    s_clients_mtx = xSemaphoreCreateMutex();
    clients_init();
    configASSERT(pdMS_TO_TICKS(BRIDGE_LOG_WAKE_MS)>0);
    configASSERT(xTaskCreate(log_dispatch_task, "log_dispatch", BRIDGE_LOG_TASK_STACK,
                            NULL, BRIDGE_LOG_TASK_PRIORITY, NULL)==pdPASS);

#if CONFIG_BRIDGE_LOG_TEST_HZ > 0
    configASSERT(xTaskCreate(log_fixture_task, "log_fixture", BRIDGE_LOG_TASK_STACK,
                            NULL, BRIDGE_LOG_TASK_PRIORITY, NULL)==pdPASS);
#endif
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    s_sta_netif = esp_netif_create_default_wifi_sta();

    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &on_wifi_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, &on_ip_event, NULL));

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    wifi_config_t wifi = {0};
    snprintf((char *)wifi.sta.ssid, sizeof(wifi.sta.ssid), "%s", WIFI_SSID);
    snprintf((char *)wifi.sta.password, sizeof(wifi.sta.password), "%s", WIFI_PASS);

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi));
    ESP_ERROR_CHECK(esp_wifi_start());

    /*
     * This bridge is latency-sensitive and Linux terminal-driven, so Wi-Fi power
     * saving stays disabled to avoid extra reconnect/jitter surprises.
     */
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
}
