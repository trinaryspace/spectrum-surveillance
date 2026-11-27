idf_component_register(
    SRCS "proto.c"
    INCLUDE_DIRS "include"
    PRIV_REQUIRES esp_driver_usb_serial_jtag esp_app_format esp_timer esp_hw_support log
)
