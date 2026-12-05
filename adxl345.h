#ifndef ADXL345_H
#define ADXL345_H

#include <stdbool.h>
#include <stdint.h>

#define ADXL345_DEVICE_ID 0xE5u

#define ADXL345_INT_SINGLE_TAP (1u << 6)
#define ADXL345_INT_DOUBLE_TAP (1u << 5)
#define ADXL345_INT_ACTIVITY   (1u << 4)
#define ADXL345_INT_INACTIVITY (1u << 3)
#define ADXL345_INT_FREE_FALL  (1u << 2)
#define ADXL345_INT_WATERMARK  (1u << 1)
#define ADXL345_INT_OVERRUN    (1u << 0)

typedef struct {
    uint8_t odr_code;
    uint8_t range_code;
    uint8_t watermark;
    uint8_t event_mask;
} adxl345_config_t;

bool adxl345_init(uint8_t *device_id);
bool adxl345_configure(const adxl345_config_t *config);
bool adxl345_start(void);
bool adxl345_reset_fifo(void);
bool adxl345_stop(void);
bool adxl345_set_self_test(bool enabled);
bool adxl345_read_fifo_status(uint8_t *status);
bool adxl345_read_interrupt_source(uint8_t *source);
bool adxl345_read_xyz(int16_t xyz[3]);

#endif
