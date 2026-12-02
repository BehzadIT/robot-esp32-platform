#pragma once
/* Compile-time gateway policy; changing qualified limits requires requalification. */
#define BRIDGE_WS_PATH "/ws/logs"
#define BRIDGE_WS_SDK_LOG_LEVEL ESP_LOG_ERROR
#define BRIDGE_WS_TEXT_HEADER_MAX 4
#define BRIDGE_WS_TCP_NODELAY 1
#define BRIDGE_HTTP_PORT 80
#define BRIDGE_MAX_CLIENTS 4
#define BRIDGE_HTTPD_SOCKET_BUDGET (BRIDGE_MAX_CLIENTS + 3)
#define BRIDGE_MESSAGE_MAX 512
#define BRIDGE_MICROSECONDS_PER_SECOND 1000000ULL
#define BRIDGE_LOG_TEST_LINE_BYTES 384
#define BRIDGE_HEALTH_MAX 1536
#define BRIDGE_LOG_SLOTS 8
#define BRIDGE_LOG_STORAGE_MAX 6144
#define BRIDGE_LOG_WAKE_MS 10
#define BRIDGE_HTTPD_STACK_BYTES 6144
#define BRIDGE_LOG_TASK_STACK 3072
#define BRIDGE_LOG_TASK_PRIORITY 4
_Static_assert(BRIDGE_MAX_CLIENTS == 4 && BRIDGE_LOG_SLOTS == 8,
               "US-008 qualification assumes four clients and eight slots");
