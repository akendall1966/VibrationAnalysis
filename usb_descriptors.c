#include <stdint.h>
#include <stddef.h>

#include "pico/unique_id.h"
#include "tusb.h"

enum {
    ITF_NUM_CDC = 0,
    ITF_NUM_CDC_DATA,
    ITF_NUM_TOTAL
};

#define EPNUM_CDC_NOTIF 0x81u
#define EPNUM_CDC_OUT 0x02u
#define EPNUM_CDC_IN 0x82u
#define CONFIG_TOTAL_LEN (TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN)

static const tusb_desc_device_t device_descriptor = {
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = 0x0200,
    .bDeviceClass = TUSB_CLASS_MISC,
    .bDeviceSubClass = MISC_SUBCLASS_COMMON,
    .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    /* Development identifiers; replace with assigned IDs before distribution. */
    .idVendor = 0xCAFE,
    .idProduct = 0x4010,
    .bcdDevice = 0x0100,
    .iManufacturer = 1,
    .iProduct = 2,
    .iSerialNumber = 3,
    .bNumConfigurations = 1
};

static const uint8_t configuration_descriptor[] = {
    TUD_CONFIG_DESCRIPTOR(1, ITF_NUM_TOTAL, 0, CONFIG_TOTAL_LEN, 0u, 100),
    TUD_CDC_DESCRIPTOR(ITF_NUM_CDC, 4, EPNUM_CDC_NOTIF, 8,
                       EPNUM_CDC_OUT, EPNUM_CDC_IN, 64)
};

uint8_t const *tud_descriptor_device_cb(void) {
    return (uint8_t const *)&device_descriptor;
}

uint8_t const *tud_descriptor_configuration_cb(uint8_t index) {
    (void)index;
    return configuration_descriptor;
}

uint16_t const *tud_descriptor_string_cb(uint8_t index, uint16_t langid) {
    (void)langid;

    static uint16_t descriptor[32];
    static const char *const strings[] = {
        "",
        "BTT ADXL345 Sensor",
        "USB Vibration Sensor",
        NULL
    };
    char serial[17];
    const char *text;
    uint8_t length = 0;

    if (index == 0u) {
        descriptor[1] = 0x0409u;
        descriptor[0] = (uint16_t)((TUSB_DESC_STRING << 8) | 4u);
        return descriptor;
    }

    if (index == 3u) {
        pico_unique_board_id_t id;
        static const char hex[] = "0123456789ABCDEF";
        pico_get_unique_board_id(&id);
        for (size_t i = 0; i < sizeof(id.id); ++i) {
            serial[i * 2u] = hex[id.id[i] >> 4];
            serial[i * 2u + 1u] = hex[id.id[i] & 0x0Fu];
        }
        serial[16] = '\0';
        text = serial;
    } else if (index < (sizeof(strings) / sizeof(strings[0]))) {
        text = strings[index];
    } else {
        return NULL;
    }

    while (text[length] != '\0' && length < 31u) {
        descriptor[length + 1u] = (uint8_t)text[length];
        ++length;
    }
    descriptor[0] = (uint16_t)((TUSB_DESC_STRING << 8) |
                               (uint16_t)(2u * length + 2u));
    return descriptor;
}
