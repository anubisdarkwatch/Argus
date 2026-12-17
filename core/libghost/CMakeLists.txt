cmake_minimum_required(VERSION 3.16)
project(libghost C)

set(CMAKE_C_STANDARD 99)
set(CMAKE_C_STANDARD_REQUIRED ON)

add_library(ghost STATIC
    src/ghost_crypto.c
    src/ghost_protocol.c
    src/ghost_nrf24.c
    src/ghost_cc1101.c
    src/ghost_suite.c
    src/ghost_phantom.c
    src/ghost_node.c
)
target_include_directories(ghost PUBLIC include)

if(MSVC)
    target_compile_options(ghost PRIVATE /W4)
else()
    target_compile_options(ghost PRIVATE -Wall -Wextra -Werror)
endif()

enable_testing()
add_executable(test_ghost tests/test_ghost.c)
target_link_libraries(test_ghost PRIVATE ghost)
add_test(NAME test_ghost COMMAND test_ghost)
