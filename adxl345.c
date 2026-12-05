#include "adxl345.h"

#include <stddef.h>

#include "hardware/gpio.h"
#include "hardware/spi.h"
#include "pico/stdlib.h"

#define ADXL345_PIN_MISO 8u
#define ADXL345_PIN_CS 9u
#define ADXL345_PIN_SCLK 10u
#define ADXL345_PIN_MOSI 11u

#define REG_DEVID 0x00u
#define REG_THRESH_TAP 0x1Du
#define REG_DUR 0x21u
#define REG_LATENT 0x22u
#define REG_WINDOW 0x23u
#define REG_THRESH_ACT 0x24u
#define REG_THRESH_INACT 0x25u
#define REG_TIME_INACT 0x26u
#define REG_ACT_INACT_CTL 0x27u
#define REG_THRESH_FF 0x28u
#define REG_TIME_FF 0x29u
#define REG_TAP_AXES 0x2Au
#define REG_BW_RATE 0x2Cu
#define REG_POWER_CTL 0x2Du
#define REG_INT_ENABLE 0x2Eu
#define REG_INT_MAP 0x2Fu
#define REG_INT_SOURCE 0x30u
#define REG_DATA_FORMAT 0x31u
#define REG_DATAX0 0x32u
#define REG_FIFO_CTL 0x38u
#define REG_FIFO_STATUS 0x39u

#define POWER_CTL_MEASURE 0x08u
#define DATA_FORMAT_FULL_RES 0x08u
#define DATA_FORMAT_SELF_TEST 0x80u
#define FIFO_MODE_BYPASS 0x00u
#define FIFO_MODE_STREAM 0x80u

static adxl345_config_t current_config;
static uint8_t current_data_format;

static bool read_registers(uint8_t address, uint8_t *data, size_t length) {
    if (data == NULL || length == 0u || length > 6u) {
        return false;
    }

    uint8_t tx[7] = {0};
    uint8_t rx[7] = {0};
    tx[0] = (uint8_t)(0x80u | (length > 1u ? 0x40u : 0u) | (address & 0x3Fu));

    gpio_put(ADXL345_PIN_CS, 0);
    int transferred = spi_write_read_blocking(spi1, tx, rx, length + 1u);
    gpio_put(ADXL345_PIN_CS, 1);
    if (transferred != (int)(length + 1u)) {
        return false;
    }

    for (size_t i = 0; i < length; ++i) {
        data[i] = rx[i + 1u];
    }
    return true;
}

static bool write_register(uint8_t address, uint8_t value) {
    uint8_t tx[2] = {(uint8_t)(address & 0x3Fu), value};

    gpio_put(ADXL345_PIN_CS, 0);
    int transferred = spi_write_blocking(spi1, tx, sizeof(tx));
    gpio_put(ADXL345_PIN_CS, 1);
    return transferred == (int)sizeof(tx);
}

static bool read_register(uint8_t address, uint8_t *value) {
    return read_registers(address, value, 1u);
}

bool adxl345_init(uint8_t *device_id) {
    spi_init(spi1, 4000000u);
    spi_set_format(spi1, 8u, SPI_CPOL_1, SPI_CPHA_1, SPI_MSB_FIRST);

    gpio_set_function(ADXL345_PIN_MISO, GPIO_FUNC_SPI);
    gpio_set_function(ADXL345_PIN_SCLK, GPIO_FUNC_SPI);
    gpio_set_function(ADXL345_PIN_MOSI, GPIO_FUNC_SPI);
    gpio_init(ADXL345_PIN_CS);
    gpio_set_dir(ADXL345_PIN_CS, GPIO_OUT);
    gpio_put(ADXL345_PIN_CS, 1);

    uint8_t id = 0;
    if (!read_register(REG_DEVID, &id)) {
        return false;
    }
    if (device_id != NULL) {
        *device_id = id;
    }
    return id == ADXL345_DEVICE_ID;
}

bool adxl345_configure(const adxl345_config_t *config) {
    if (config == NULL || config->odr_code > 0x0Fu ||
        config->range_code > 3u || config->watermark == 0u ||
        config->watermark > 31u) {
        return false;
    }

    if (!write_register(REG_POWER_CTL, 0u) ||
        !write_register(REG_INT_ENABLE, 0u) ||
        !write_register(REG_FIFO_CTL, FIFO_MODE_BYPASS) ||
        !write_register(REG_BW_RATE, config->odr_code)) {
        return false;
    }

    current_data_format =
        (uint8_t)(DATA_FORMAT_FULL_RES | config->range_code);
    if (!write_register(REG_DATA_FORMAT, current_data_format)) {
        return false;
    }

    /* Conservative defaults; applications should tune these for their mount. */
    if (!write_register(REG_THRESH_TAP, 0x30u) ||
        !write_register(REG_DUR, 0x20u) ||
        !write_register(REG_LATENT, 0x20u) ||
        !write_register(REG_WINDOW, 0xF0u) ||
        !write_register(REG_THRESH_ACT, 0x08u) ||
        !write_register(REG_THRESH_INACT, 0x04u) ||
        !write_register(REG_TIME_INACT, 0x02u) ||
        !write_register(REG_ACT_INACT_CTL, 0xFFu) ||
        !write_register(REG_THRESH_FF, 0x07u) ||
        !write_register(REG_TIME_FF, 0x14u) ||
        !write_register(REG_TAP_AXES, 0x07u) ||
        !write_register(REG_INT_MAP, 0u)) {
        return false;
    }

    current_config = *config;
    uint8_t interrupt_mask =
        (uint8_t)(ADXL345_INT_WATERMARK | ADXL345_INT_OVERRUN |
                  config->event_mask);
    uint8_t fifo_control =
        (uint8_t)(FIFO_MODE_STREAM | config->watermark);

    uint8_t discarded;
    if (!write_register(REG_FIFO_CTL, fifo_control) ||
        !write_register(REG_INT_ENABLE, interrupt_mask) ||
        !read_register(REG_INT_SOURCE, &discarded)) {
        return false;
    }
    return true;
}

bool adxl345_start(void) {
    uint8_t fifo_control =
        (uint8_t)(FIFO_MODE_STREAM | current_config.watermark);
    uint8_t discarded;

    return write_register(REG_POWER_CTL, 0u) &&
           write_register(REG_FIFO_CTL, FIFO_MODE_BYPASS) &&
           read_register(REG_INT_SOURCE, &discarded) &&
           write_register(REG_FIFO_CTL, fifo_control) &&
           write_register(REG_POWER_CTL, POWER_CTL_MEASURE);
}

bool adxl345_reset_fifo(void) {
    uint8_t fifo_control =
        (uint8_t)(FIFO_MODE_STREAM | current_config.watermark);
    uint8_t discarded;

    return write_register(REG_FIFO_CTL, FIFO_MODE_BYPASS) &&
           read_register(REG_INT_SOURCE, &discarded) &&
           write_register(REG_FIFO_CTL, fifo_control);
}

bool adxl345_stop(void) {
    uint8_t discarded;
    return write_register(REG_POWER_CTL, 0u) &&
           write_register(REG_FIFO_CTL, FIFO_MODE_BYPASS) &&
           read_register(REG_INT_SOURCE, &discarded);
}

bool adxl345_set_self_test(bool enabled) {
    uint8_t format = current_data_format;
    if (enabled) {
        format |= DATA_FORMAT_SELF_TEST;
    }
    return write_register(REG_DATA_FORMAT, format);
}

bool adxl345_read_fifo_status(uint8_t *status) {
    return read_register(REG_FIFO_STATUS, status);
}

bool adxl345_read_interrupt_source(uint8_t *source) {
    return read_register(REG_INT_SOURCE, source);
}

bool adxl345_read_xyz(int16_t xyz[3]) {
    if (xyz == NULL) {
        return false;
    }

    uint8_t data[6];
    if (!read_registers(REG_DATAX0, data, sizeof(data))) {
        return false;
    }

    for (size_t axis = 0; axis < 3u; ++axis) {
        uint16_t raw =
            (uint16_t)data[axis * 2u] |
            (uint16_t)((uint16_t)data[axis * 2u + 1u] << 8);
        xyz[axis] = (int16_t)raw;
    }
    return true;
}
