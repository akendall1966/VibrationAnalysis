#include "adxl345.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "hardware/gpio.h"
#include "hardware/sync.h"
#include "pico/stdlib.h"
#include "tusb.h"

#define PROTOCOL_VERSION 1u
#define FRAME_HEADER_SIZE 12u
#define FRAME_MAX_PAYLOAD 128u
#define FRAME_BUFFER_SIZE (FRAME_HEADER_SIZE + FRAME_MAX_PAYLOAD)

#define FRAME_TYPE_COMMAND 1u
#define FRAME_TYPE_RESPONSE 2u
#define FRAME_TYPE_SAMPLES 3u
#define FRAME_TYPE_EVENT 4u

#define COMMAND_INFO 0x01u
#define COMMAND_STATUS 0x02u
#define COMMAND_CONFIG 0x03u
#define COMMAND_START 0x04u
#define COMMAND_ARM_TRIGGER 0x05u
#define COMMAND_STOP 0x06u
#define COMMAND_SELF_TEST 0x07u

#define STATUS_OK 0u
#define STATUS_BAD_COMMAND 1u
#define STATUS_BAD_LENGTH 2u
#define STATUS_BAD_STATE 3u
#define STATUS_BAD_CONFIG 4u
#define STATUS_SENSOR_ERROR 5u

#define CAPTURE_IDLE 0u
#define CAPTURE_CONTINUOUS 1u
#define CAPTURE_ARMED 2u
#define CAPTURE_TRIGGERED 3u
#define CAPTURE_DRAINING 4u

#define EVENT_SENSOR_INTERRUPT 1u
#define EVENT_TRIGGERED 2u
#define EVENT_CAPTURE_COMPLETE 3u
#define EVENT_DATA_LOSS 4u
#define TRIGGER_REASON_SOFTWARE 1u
#define TRIGGER_REASON_SENSOR 2u

#define SAMPLE_FLAG_DATA_LOSS 0x01u
#define SAMPLE_FLAG_TRIGGERED 0x02u

#define ADXL_INT_GPIO 4u
#define FIFO_POLL_INTERVAL_US 6000u
#define FIFO_SAMPLE_CAPACITY 8192u
#define FIFO_SAMPLE_MASK (FIFO_SAMPLE_CAPACITY - 1u)
#define RESPONSE_QUEUE_CAPACITY 16u
#define RESPONSE_QUEUE_MASK (RESPONSE_QUEUE_CAPACITY - 1u)
#define SAMPLE_BLOCK_SIZE 16u
#define SAMPLE_PAYLOAD_METADATA_SIZE 20u

typedef struct {
    int16_t x;
    int16_t y;
    int16_t z;
} sample_t;

typedef struct {
    uint32_t sequence;
    uint16_t payload_length;
    uint8_t payload[FRAME_MAX_PAYLOAD];
} response_frame_t;

typedef struct {
    uint8_t odr_code;
    uint8_t range_code;
    uint8_t watermark;
    uint8_t event_mask;
    uint16_t trigger_threshold_counts;
    uint16_t pre_trigger_samples;
    uint32_t post_trigger_samples;
} capture_config_t;

static const uint32_t odr_millihz[16] = {
    100u, 200u, 390u, 780u, 1560u, 3130u, 6250u, 12500u,
    25000u, 50000u, 100000u, 200000u, 400000u, 800000u,
    1600000u, 3200000u
};

static sample_t sample_ring[FIFO_SAMPLE_CAPACITY];
static response_frame_t response_queue[RESPONSE_QUEUE_CAPACITY];
static capture_config_t capture_config = {
    .odr_code = 0x0Fu,
    .range_code = 3u,
    .watermark = 16u,
    .event_mask = 0u,
    .trigger_threshold_counts = 0u,
    .pre_trigger_samples = 320u,
    .post_trigger_samples = 3200u
};

static uint8_t capture_state = CAPTURE_IDLE;
static uint8_t sensor_id;
static bool sensor_present;
static bool sensor_fault;
static bool data_loss_since_block;
static bool trigger_end_reached;
static bool limit_to_trigger_end;
static bool stop_requested;
static uint32_t stop_request_sequence;
static uint32_t ring_head;
static uint32_t emit_cursor;
static uint8_t response_queue_head;
static uint8_t response_queue_count;
static uint32_t trigger_end_index;
static uint32_t dropped_samples;
static uint32_t fifo_overruns;
static uint32_t tx_frame_sequence;
static uint32_t last_fifo_poll_us;
static volatile uint32_t irq_timestamp_low;
static volatile bool irq_pending;
static bool sensor_startup_pending;
static uint64_t sensor_ready_at_us;
static uint8_t parser_buffer[FRAME_BUFFER_SIZE];
static size_t parser_length;
static int32_t baseline_q8[3];
static bool baseline_initialized;
static uint64_t current_block_timestamp_us;

static void service_fifo(void);
static void service_pending_replies(void);
static void send_pending_samples(void);
static void parse_command_frame(const uint8_t *frame, uint16_t payload_length,
                                uint32_t sequence);
static void reply(uint32_t sequence, uint8_t command, uint8_t status,
                  const uint8_t *extra, uint16_t extra_length);

static uint16_t read_u16(const uint8_t *data) {
    return (uint16_t)data[0] | (uint16_t)((uint16_t)data[1] << 8);
}

static uint32_t read_u32(const uint8_t *data) {
    return (uint32_t)data[0] |
           ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) |
           ((uint32_t)data[3] << 24);
}

static void write_u16(uint8_t *data, uint16_t value) {
    data[0] = (uint8_t)value;
    data[1] = (uint8_t)(value >> 8);
}

static void write_u32(uint8_t *data, uint32_t value) {
    data[0] = (uint8_t)value;
    data[1] = (uint8_t)(value >> 8);
    data[2] = (uint8_t)(value >> 16);
    data[3] = (uint8_t)(value >> 24);
}

static void write_u64(uint8_t *data, uint64_t value) {
    write_u32(data, (uint32_t)value);
    write_u32(data + 4, (uint32_t)(value >> 32));
}

static bool send_frame(uint8_t type, uint32_t sequence,
                       const uint8_t *payload, uint16_t payload_length) {
    if (payload_length > FRAME_MAX_PAYLOAD) {
        return false;
    }

    uint8_t frame[FRAME_BUFFER_SIZE];
    frame[0] = 'A';
    frame[1] = 'D';
    frame[2] = 'X';
    frame[3] = 'L';
    frame[4] = PROTOCOL_VERSION;
    frame[5] = type;
    write_u16(frame + 6, payload_length);
    write_u32(frame + 8, sequence);
    if (payload_length > 0u && payload != NULL) {
        memcpy(frame + FRAME_HEADER_SIZE, payload, payload_length);
    }

    uint16_t frame_length = (uint16_t)(FRAME_HEADER_SIZE + payload_length);
    if (tud_cdc_write_available() < frame_length) {
        return false;
    }
    if (tud_cdc_write(frame, frame_length) != frame_length) {
        return false;
    }
    tud_cdc_write_flush();
    return true;
}

static void reply(uint32_t sequence, uint8_t command, uint8_t status,
                  const uint8_t *extra, uint16_t extra_length) {
    if (extra_length > FRAME_MAX_PAYLOAD - 2u) {
        extra_length = FRAME_MAX_PAYLOAD - 2u;
    }
    if (response_queue_count >= RESPONSE_QUEUE_CAPACITY) {
        panic("CDC response queue overflow");
    }

    uint8_t tail = (uint8_t)((response_queue_head + response_queue_count) &
                             RESPONSE_QUEUE_MASK);
    response_frame_t *response = &response_queue[tail];
    response->sequence = sequence;
    response->payload_length = (uint16_t)(extra_length + 2u);
    response->payload[0] = command;
    response->payload[1] = status;
    if (extra_length > 0u && extra != NULL) {
        memcpy(response->payload + 2, extra, extra_length);
    }
    ++response_queue_count;
}

static void service_pending_replies(void) {
    while (response_queue_count > 0u) {
        response_frame_t *response = &response_queue[response_queue_head];
        if (!send_frame(FRAME_TYPE_RESPONSE, response->sequence,
                        response->payload, response->payload_length)) {
            return;
        }
        response_queue_head =
            (uint8_t)((response_queue_head + 1u) & RESPONSE_QUEUE_MASK);
        --response_queue_count;
    }
}

static void send_event(uint8_t event, uint8_t reason, uint32_t sample_index,
                       uint32_t detail) {
    uint8_t payload[10];
    payload[0] = event;
    payload[1] = reason;
    write_u32(payload + 2, sample_index);
    write_u32(payload + 6, detail);
    if (!send_frame(FRAME_TYPE_EVENT, tx_frame_sequence++, payload,
                    sizeof(payload))) {
        data_loss_since_block = true;
    }
}

static void irq_callback(uint gpio, uint32_t events) {
    if (gpio == ADXL_INT_GPIO && (events & GPIO_IRQ_EDGE_RISE) != 0u) {
        irq_timestamp_low = time_us_32();
        irq_pending = true;
    }
}

static bool consume_irq(uint32_t *timestamp_low) {
    uint32_t interrupt_state = save_and_disable_interrupts();
    bool pending = irq_pending;
    if (pending) {
        *timestamp_low = irq_timestamp_low;
        irq_pending = false;
    }
    restore_interrupts(interrupt_state);
    return pending;
}

static uint64_t reconstruct_irq_time(uint32_t timestamp_low) {
    uint64_t now = time_us_64();
    uint32_t age = (uint32_t)((uint32_t)now - timestamp_low);
    return now - age;
}

static void reset_history(void) {
    ring_head = 0u;
    emit_cursor = 0u;
    dropped_samples = 0u;
    fifo_overruns = 0u;
    data_loss_since_block = false;
    baseline_initialized = false;
    trigger_end_reached = false;
    limit_to_trigger_end = false;
}

static void advance_emit_cursor_if_overrun(void) {
    uint32_t queued = ring_head - emit_cursor;
    if (queued > FIFO_SAMPLE_CAPACITY) {
        uint32_t lost = queued - FIFO_SAMPLE_CAPACITY;
        emit_cursor += lost;
        dropped_samples += lost;
        data_loss_since_block = true;
        send_event(EVENT_DATA_LOSS, 0u, emit_cursor, lost);
    }
}

static void fire_trigger(uint32_t trigger_index, uint8_t reason,
                         uint32_t detail) {
    if (capture_state != CAPTURE_ARMED) {
        return;
    }

    uint32_t history = ring_head;
    if (history > FIFO_SAMPLE_CAPACITY) {
        history = FIFO_SAMPLE_CAPACITY;
    }
    uint32_t pre_samples = capture_config.pre_trigger_samples;
    if (pre_samples > history) {
        pre_samples = history;
    }

    emit_cursor = ring_head - pre_samples;
    trigger_end_index = trigger_index + 1u +
                        capture_config.post_trigger_samples;
    capture_state = CAPTURE_TRIGGERED;
    limit_to_trigger_end = true;
    trigger_end_reached = capture_config.post_trigger_samples == 0u;
    send_event(EVENT_TRIGGERED, reason, trigger_index, detail);
}

static int32_t update_baseline(int16_t value, uint8_t axis) {
    int32_t value_q8 = (int32_t)value * 256;
    if (!baseline_initialized) {
        baseline_q8[axis] = value_q8;
        return 0;
    }
    int32_t difference = value_q8 - baseline_q8[axis];
    baseline_q8[axis] += difference / 64;
    return value_q8 - baseline_q8[axis];
}

static void append_sample(const int16_t xyz[3]) {
    uint32_t sample_index = ring_head;
    sample_ring[ring_head & FIFO_SAMPLE_MASK].x = xyz[0];
    sample_ring[ring_head & FIFO_SAMPLE_MASK].y = xyz[1];
    sample_ring[ring_head & FIFO_SAMPLE_MASK].z = xyz[2];
    ++ring_head;

    int32_t deviation[3];
    deviation[0] = update_baseline(xyz[0], 0u);
    deviation[1] = update_baseline(xyz[1], 1u);
    deviation[2] = update_baseline(xyz[2], 2u);
    baseline_initialized = true;

    if (capture_state == CAPTURE_ARMED &&
        capture_config.trigger_threshold_counts > 0u) {
        int32_t threshold =
            (int32_t)capture_config.trigger_threshold_counts * 256;
        for (size_t axis = 0; axis < 3u; ++axis) {
            if (deviation[axis] >= threshold || deviation[axis] <= -threshold) {
                fire_trigger(sample_index, TRIGGER_REASON_SOFTWARE,
                             capture_config.trigger_threshold_counts);
                break;
            }
        }
    }

    if (capture_state == CAPTURE_TRIGGERED &&
        ring_head >= trigger_end_index) {
        trigger_end_reached = true;
    }

    if (capture_state == CAPTURE_CONTINUOUS ||
        capture_state == CAPTURE_TRIGGERED ||
        capture_state == CAPTURE_DRAINING) {
        advance_emit_cursor_if_overrun();
    }
}

static void drain_fifo_once(void) {
    uint8_t interrupt_source = 0u;
    uint8_t fifo_status = 0u;
    if (!adxl345_read_interrupt_source(&interrupt_source) ||
        !adxl345_read_fifo_status(&fifo_status)) {
        sensor_fault = true;
        return;
    }

    if ((interrupt_source & ADXL345_INT_OVERRUN) != 0u) {
        ++fifo_overruns;
        data_loss_since_block = true;
        send_event(EVENT_DATA_LOSS, 1u, ring_head, fifo_overruns);
    }

    uint8_t entries = (uint8_t)(fifo_status & 0x3Fu);
    if (entries > 32u) {
        entries = 32u;
    }
    for (uint8_t i = 0; i < entries; ++i) {
        int16_t xyz[3];
        if (!adxl345_read_xyz(xyz)) {
            sensor_fault = true;
            break;
        }
        append_sample(xyz);
    }

    uint8_t events = (uint8_t)(interrupt_source & capture_config.event_mask);
    if (events != 0u) {
        send_event(EVENT_SENSOR_INTERRUPT, 0u, ring_head, events);
        if (capture_state == CAPTURE_ARMED && ring_head > 0u) {
            fire_trigger(ring_head - 1u, TRIGGER_REASON_SENSOR, events);
        }
    }
}

static void service_fifo(void) {
    if (!sensor_present || sensor_fault ||
        (capture_state != CAPTURE_CONTINUOUS &&
         capture_state != CAPTURE_ARMED &&
         capture_state != CAPTURE_TRIGGERED)) {
        return;
    }

    if (sensor_startup_pending) {
        if (time_us_64() < sensor_ready_at_us) {
            return;
        }
        if (!adxl345_reset_fifo()) {
            sensor_fault = true;
            return;
        }
        sensor_startup_pending = false;
        uint32_t stale_irq;
        (void)consume_irq(&stale_irq);
        last_fifo_poll_us = time_us_32() - FIFO_POLL_INTERVAL_US;
    }

    uint32_t irq_low = 0u;
    bool had_irq = consume_irq(&irq_low);
    uint32_t now_low = time_us_32();
    if (!had_irq && (uint32_t)(now_low - last_fifo_poll_us) <
                        FIFO_POLL_INTERVAL_US) {
        return;
    }
    last_fifo_poll_us = now_low;
    current_block_timestamp_us =
        had_irq ? reconstruct_irq_time(irq_low) : time_us_64();

    drain_fifo_once();

    if (trigger_end_reached && capture_state == CAPTURE_TRIGGERED) {
        if (!adxl345_stop()) {
            sensor_fault = true;
        }
        capture_state = CAPTURE_DRAINING;
    }
}

static bool send_sample_block(void) {
    uint32_t end_index = ring_head;
    if (limit_to_trigger_end && end_index > trigger_end_index) {
        end_index = trigger_end_index;
    }
    if (emit_cursor >= end_index) {
        return false;
    }

    uint32_t available = end_index - emit_cursor;
    uint8_t count = (uint8_t)(available > SAMPLE_BLOCK_SIZE ?
                                  SAMPLE_BLOCK_SIZE : available);
    uint8_t payload[SAMPLE_PAYLOAD_METADATA_SIZE +
                    SAMPLE_BLOCK_SIZE * sizeof(sample_t)];
    write_u32(payload, emit_cursor);
    write_u64(payload + 4, current_block_timestamp_us);
    write_u32(payload + 12, odr_millihz[capture_config.odr_code]);
    payload[16] = capture_config.range_code;
    payload[17] = (uint8_t)(0x08u | capture_config.range_code);
    payload[18] = count;
    payload[19] = data_loss_since_block ? SAMPLE_FLAG_DATA_LOSS : 0u;
    if (capture_state == CAPTURE_TRIGGERED ||
        capture_state == CAPTURE_DRAINING) {
        payload[19] |= SAMPLE_FLAG_TRIGGERED;
    }

    for (uint8_t i = 0; i < count; ++i) {
        const sample_t *sample =
            &sample_ring[(emit_cursor + i) & FIFO_SAMPLE_MASK];
        size_t offset = SAMPLE_PAYLOAD_METADATA_SIZE +
                        (size_t)i * sizeof(sample_t);
        write_u16(payload + offset, (uint16_t)sample->x);
        write_u16(payload + offset + 2u, (uint16_t)sample->y);
        write_u16(payload + offset + 4u, (uint16_t)sample->z);
    }

    uint16_t payload_length =
        (uint16_t)(SAMPLE_PAYLOAD_METADATA_SIZE +
                   (size_t)count * sizeof(sample_t));
    if (!send_frame(FRAME_TYPE_SAMPLES, tx_frame_sequence++, payload,
                    payload_length)) {
        return false;
    }

    emit_cursor += count;
    data_loss_since_block = false;
    return true;
}

static void send_pending_samples(void) {
    if (capture_state != CAPTURE_CONTINUOUS &&
        capture_state != CAPTURE_TRIGGERED &&
        capture_state != CAPTURE_DRAINING) {
        return;
    }

    for (uint8_t blocks = 0; blocks < 4u; ++blocks) {
        if (!send_sample_block()) {
            break;
        }
    }

    uint32_t drain_end = ring_head;
    if (limit_to_trigger_end && drain_end > trigger_end_index) {
        drain_end = trigger_end_index;
    }
    if (capture_state == CAPTURE_DRAINING && emit_cursor >= drain_end) {
        capture_state = CAPTURE_IDLE;
        limit_to_trigger_end = false;
        send_event(EVENT_CAPTURE_COMPLETE, 0u, ring_head, dropped_samples);
    }
}

static bool start_sensor(void) {
    if (!sensor_present || sensor_fault) {
        return false;
    }
    if (!adxl345_start()) {
        sensor_fault = true;
        return false;
    }
    sensor_ready_at_us =
        time_us_64() + (1000000000ull /
                        odr_millihz[capture_config.odr_code]) + 1100u;
    sensor_startup_pending = true;
    return true;
}

static bool start_capture(void) {
    if (!start_sensor()) {
        return false;
    }
    capture_state = CAPTURE_CONTINUOUS;
    return true;
}

static void handle_stop_request(void) {
    stop_requested = false;
    uint8_t previous_state = capture_state;

    if (previous_state == CAPTURE_DRAINING) {
        reply(stop_request_sequence, COMMAND_STOP, STATUS_OK, NULL, 0u);
        return;
    }

    if (sensor_present && !sensor_fault && sensor_startup_pending) {
        if (!adxl345_stop()) {
            sensor_fault = true;
        }
        sensor_startup_pending = false;
    } else if (sensor_present && !sensor_fault &&
        (previous_state == CAPTURE_CONTINUOUS ||
         previous_state == CAPTURE_TRIGGERED)) {
        for (uint8_t attempt = 0; attempt < 4u; ++attempt) {
            uint8_t status = 0u;
            if (!adxl345_read_fifo_status(&status)) {
                sensor_fault = true;
                break;
            }
            if ((status & 0x3Fu) == 0u) {
                break;
            }
            current_block_timestamp_us = time_us_64();
            drain_fifo_once();
        }
        if (!adxl345_stop()) {
            sensor_fault = true;
        }
    } else if (sensor_present && !sensor_fault &&
               previous_state == CAPTURE_ARMED) {
        if (!adxl345_stop()) {
            sensor_fault = true;
        }
    }

    if (previous_state == CAPTURE_CONTINUOUS ||
        previous_state == CAPTURE_TRIGGERED) {
        capture_state = CAPTURE_DRAINING;
        limit_to_trigger_end = previous_state == CAPTURE_TRIGGERED;
    } else {
        capture_state = CAPTURE_IDLE;
    }
    reply(stop_request_sequence, COMMAND_STOP,
          sensor_fault ? STATUS_SENSOR_ERROR : STATUS_OK, NULL, 0u);
}

static bool average_samples(int32_t average[3], uint8_t count,
                           uint32_t period_us) {
    int64_t total[3] = {0, 0, 0};
    for (uint8_t i = 0; i < count; ++i) {
        int16_t xyz[3];
        if (!adxl345_read_xyz(xyz)) {
            return false;
        }
        for (size_t axis = 0; axis < 3u; ++axis) {
            total[axis] += xyz[axis];
        }
        sleep_us(period_us);
    }
    for (size_t axis = 0; axis < 3u; ++axis) {
        average[axis] = (int32_t)(total[axis] / count);
    }
    return true;
}

static void run_self_test(uint32_t sequence) {
    if (capture_state != CAPTURE_IDLE) {
        reply(sequence, COMMAND_SELF_TEST, STATUS_BAD_STATE, NULL, 0u);
        return;
    }
    if (!sensor_present || sensor_fault) {
        reply(sequence, COMMAND_SELF_TEST, STATUS_SENSOR_ERROR, NULL, 0u);
        return;
    }
    if (capture_config.odr_code < 0x0Au ||
        capture_config.odr_code == 0x0Eu) {
        reply(sequence, COMMAND_SELF_TEST, STATUS_BAD_CONFIG, NULL, 0u);
        return;
    }

    uint32_t rate_millihz = odr_millihz[capture_config.odr_code];
    uint32_t period_us = 1000000000u / rate_millihz;
    if (!start_sensor()) {
        sensor_fault = true;
        reply(sequence, COMMAND_SELF_TEST, STATUS_SENSOR_ERROR, NULL, 0u);
        return;
    }
    uint32_t startup_us =
        (uint32_t)(1000000000ull / rate_millihz) + 1100u;
    sleep_us(startup_us);
    sensor_startup_pending = false;
    if (!adxl345_reset_fifo()) {
        sensor_fault = true;
        (void)adxl345_stop();
        reply(sequence, COMMAND_SELF_TEST, STATUS_SENSOR_ERROR, NULL, 0u);
        return;
    }

    int32_t baseline[3];
    int32_t stimulated[3];
    uint32_t settle_us = (uint32_t)((4ull * 1000000000ull) / rate_millihz);
    if (!average_samples(baseline, 8u, period_us) ||
        !adxl345_set_self_test(true)) {
        sensor_fault = true;
        (void)adxl345_stop();
        reply(sequence, COMMAND_SELF_TEST, STATUS_SENSOR_ERROR, NULL, 0u);
        return;
    }

    sleep_us(settle_us);
    bool read_ok = average_samples(stimulated, 8u, period_us);
    bool disable_ok = adxl345_set_self_test(false);
    bool stop_ok = adxl345_stop();
    if (!read_ok || !disable_ok || !stop_ok) {
        sensor_fault = true;
        reply(sequence, COMMAND_SELF_TEST, STATUS_SENSOR_ERROR, NULL, 0u);
        return;
    }

    uint8_t result[6];
    for (size_t axis = 0; axis < 3u; ++axis) {
        int32_t delta = stimulated[axis] - baseline[axis];
        if (delta > INT16_MAX) {
            delta = INT16_MAX;
        } else if (delta < INT16_MIN) {
            delta = INT16_MIN;
        }
        write_u16(result + axis * 2u, (uint16_t)(int16_t)delta);
    }
    reply(sequence, COMMAND_SELF_TEST, STATUS_OK, result, sizeof(result));
}

static void send_status(uint32_t sequence) {
    uint8_t payload[32] = {0};
    uint8_t fifo_status = 0u;
    if (sensor_present) {
        (void)adxl345_read_fifo_status(&fifo_status);
    }

    payload[0] = sensor_id;
    payload[1] = capture_state;
    payload[2] = sensor_present ? 1u : 0u;
    payload[3] = sensor_fault ? 1u : 0u;
    payload[4] = capture_config.odr_code;
    payload[5] = capture_config.range_code;
    payload[6] = capture_config.watermark;
    payload[7] = capture_config.event_mask;
    payload[8] = (uint8_t)(fifo_status & 0x3Fu);
    write_u32(payload + 9, ring_head);
    write_u32(payload + 13, dropped_samples);
    write_u32(payload + 17, fifo_overruns);
    write_u16(payload + 21, capture_config.trigger_threshold_counts);
    write_u16(payload + 23, capture_config.pre_trigger_samples);
    write_u32(payload + 25, capture_config.post_trigger_samples);
    reply(sequence, COMMAND_STATUS, STATUS_OK, payload, 29u);
}

static void parse_command_frame(const uint8_t *frame, uint16_t payload_length,
                                uint32_t sequence) {
    if (payload_length == 0u) {
        reply(sequence, 0u, STATUS_BAD_LENGTH, NULL, 0u);
        return;
    }

    const uint8_t *payload = frame + FRAME_HEADER_SIZE;
    uint8_t command = payload[0];

    switch (command) {
    case COMMAND_INFO: {
        if (payload_length != 1u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        uint8_t info[10];
        info[0] = 1u;
        info[1] = 0u;
        info[2] = sensor_id;
        info[3] = ADXL_INT_GPIO;
        write_u16(info + 4, (uint16_t)FIFO_SAMPLE_CAPACITY);
        write_u32(info + 6, odr_millihz[15]);
        reply(sequence, command,
              sensor_present ? STATUS_OK : STATUS_SENSOR_ERROR,
              info, sizeof(info));
        break;
    }
    case COMMAND_STATUS:
        if (payload_length != 1u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        send_status(sequence);
        break;
    case COMMAND_CONFIG: {
        if (payload_length != 13u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        if (capture_state != CAPTURE_IDLE) {
            reply(sequence, command, STATUS_BAD_STATE, NULL, 0u);
            return;
        }
        if (!sensor_present || sensor_fault) {
            reply(sequence, command, STATUS_SENSOR_ERROR, NULL, 0u);
            return;
        }

        capture_config_t candidate = {
            .odr_code = payload[1],
            .range_code = payload[2],
            .watermark = payload[3],
            .event_mask = payload[4],
            .trigger_threshold_counts = read_u16(payload + 5),
            .pre_trigger_samples = read_u16(payload + 7),
            .post_trigger_samples = read_u32(payload + 9)
        };
        if (candidate.odr_code > 0x0Fu || candidate.range_code > 3u ||
            candidate.watermark == 0u || candidate.watermark > 31u ||
            (candidate.event_mask & (uint8_t)~0x7Cu) != 0u ||
            candidate.pre_trigger_samples >= FIFO_SAMPLE_CAPACITY ||
            candidate.post_trigger_samples >= FIFO_SAMPLE_CAPACITY ||
            (uint32_t)candidate.pre_trigger_samples +
                    candidate.post_trigger_samples >= FIFO_SAMPLE_CAPACITY) {
            reply(sequence, command, STATUS_BAD_CONFIG, NULL, 0u);
            return;
        }

        adxl345_config_t sensor_config = {
            .odr_code = candidate.odr_code,
            .range_code = candidate.range_code,
            .watermark = candidate.watermark,
            .event_mask = candidate.event_mask
        };
        if (!adxl345_configure(&sensor_config)) {
            sensor_fault = true;
            reply(sequence, command, STATUS_SENSOR_ERROR, NULL, 0u);
            return;
        }
        capture_config = candidate;
        reset_history();
        reply(sequence, command, STATUS_OK, NULL, 0u);
        break;
    }
    case COMMAND_START:
        if (payload_length != 1u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        if (capture_state != CAPTURE_IDLE) {
            reply(sequence, command, STATUS_BAD_STATE, NULL, 0u);
            return;
        }
        reset_history();
        if (!start_capture()) {
            reply(sequence, command, STATUS_SENSOR_ERROR, NULL, 0u);
            return;
        }
        reply(sequence, command, STATUS_OK, NULL, 0u);
        break;
    case COMMAND_ARM_TRIGGER:
        if (payload_length != 1u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        if (capture_state != CAPTURE_IDLE &&
            capture_state != CAPTURE_CONTINUOUS) {
            reply(sequence, command, STATUS_BAD_STATE, NULL, 0u);
            return;
        }
        if (capture_config.trigger_threshold_counts == 0u &&
            capture_config.event_mask == 0u) {
            reply(sequence, command, STATUS_BAD_CONFIG, NULL, 0u);
            return;
        }
        if (!sensor_present || sensor_fault) {
            reply(sequence, command, STATUS_SENSOR_ERROR, NULL, 0u);
            return;
        }
        if (capture_state == CAPTURE_IDLE) {
            reset_history();
            if (!start_sensor()) {
                sensor_fault = true;
                reply(sequence, command, STATUS_SENSOR_ERROR, NULL, 0u);
                return;
            }
        }
        capture_state = CAPTURE_ARMED;
        baseline_initialized = false;
        reply(sequence, command, STATUS_OK, NULL, 0u);
        break;
    case COMMAND_STOP:
        if (payload_length != 1u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        if (capture_state == CAPTURE_IDLE) {
            reply(sequence, command, STATUS_OK, NULL, 0u);
            return;
        }
        stop_request_sequence = sequence;
        stop_requested = true;
        break;
    case COMMAND_SELF_TEST:
        if (payload_length != 1u) {
            reply(sequence, command, STATUS_BAD_LENGTH, NULL, 0u);
            return;
        }
        run_self_test(sequence);
        break;
    default:
        reply(sequence, command, STATUS_BAD_COMMAND, NULL, 0u);
        break;
    }
}

static void discard_parser_prefix(size_t count) {
    if (count >= parser_length) {
        parser_length = 0u;
        return;
    }
    memmove(parser_buffer, parser_buffer + count, parser_length - count);
    parser_length -= count;
}

static void feed_protocol_byte(uint8_t byte) {
    if (parser_length >= sizeof(parser_buffer)) {
        discard_parser_prefix(1u);
    }
    parser_buffer[parser_length++] = byte;

    for (;;) {
        if (parser_length < 4u) {
            return;
        }
        if (parser_buffer[0] != 'A' || parser_buffer[1] != 'D' ||
            parser_buffer[2] != 'X' || parser_buffer[3] != 'L') {
            discard_parser_prefix(1u);
            continue;
        }
        if (parser_length < FRAME_HEADER_SIZE) {
            return;
        }
        uint16_t payload_length = read_u16(parser_buffer + 6);
        if (parser_buffer[4] != PROTOCOL_VERSION ||
            payload_length > FRAME_MAX_PAYLOAD) {
            discard_parser_prefix(1u);
            continue;
        }
        size_t frame_length = FRAME_HEADER_SIZE + payload_length;
        if (parser_length < frame_length) {
            return;
        }
        uint32_t sequence = read_u32(parser_buffer + 8);
        if (parser_buffer[5] == FRAME_TYPE_COMMAND) {
            parse_command_frame(parser_buffer, payload_length, sequence);
        }
        discard_parser_prefix(frame_length);
    }
}

static void service_usb_rx(void) {
    uint8_t input[64];
    while (tud_cdc_available() > 0u &&
           response_queue_count <= RESPONSE_QUEUE_CAPACITY - 7u) {
        uint32_t count = tud_cdc_read(input, sizeof(input));
        for (uint32_t i = 0; i < count; ++i) {
            feed_protocol_byte(input[i]);
        }
    }
}

int main(void) {
    stdio_init_all();
    tusb_init();

    gpio_init(ADXL_INT_GPIO);
    gpio_set_dir(ADXL_INT_GPIO, GPIO_IN);
    gpio_pull_down(ADXL_INT_GPIO);
    gpio_set_irq_enabled_with_callback(ADXL_INT_GPIO, GPIO_IRQ_EDGE_RISE,
                                       true, irq_callback);

    sensor_present = adxl345_init(&sensor_id);
    if (sensor_present) {
        adxl345_config_t sensor_config = {
            .odr_code = capture_config.odr_code,
            .range_code = capture_config.range_code,
            .watermark = capture_config.watermark,
            .event_mask = capture_config.event_mask
        };
        if (!adxl345_configure(&sensor_config)) {
            sensor_fault = true;
        }
    }

    last_fifo_poll_us = time_us_32();
    while (true) {
        tud_task();
        service_pending_replies();
        service_usb_rx();

        if (stop_requested) {
            handle_stop_request();
        }

        service_pending_replies();
        service_fifo();
        send_pending_samples();
        tud_task();
        tight_loop_contents();
    }
}

