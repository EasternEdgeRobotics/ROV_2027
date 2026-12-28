# eer_comms_multicast_transport: batched UDP multicast transport for eer_can_frame_t.
# Links only eer::comms_frame; independent of any node's generated comms code.

if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
  cmake_minimum_required(VERSION 3.25)
  project(eer_comms_multicast_transport LANGUAGES C CXX)
  set(CMAKE_CXX_STANDARD 20)
  set(CMAKE_CXX_STANDARD_REQUIRED YES)
  set(CMAKE_CXX_EXTENSIONS NO)
  if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    set(EER_WARNINGS -Wall -Wextra -Wpedantic)
  endif()
  include(CTest)
  add_subdirectory(${CMAKE_CURRENT_SOURCE_DIR}/../comms ${CMAKE_BINARY_DIR}/comms)
endif()

find_program(EER_UV uv)
if(EER_UV)
  set(EER_UDP_PYTHON_CMD ${EER_UV} run --project ${CMAKE_CURRENT_SOURCE_DIR} --frozen python)
else()
  find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
  set(EER_UDP_PYTHON_CMD ${Python3_EXECUTABLE})
endif()

add_library(eer_comms_multicast_transport STATIC
  c/src/udp.c
  c/include/eer/comms_multicast_transport/udp.h
)
add_library(eer::comms_multicast_transport ALIAS eer_comms_multicast_transport)
set_target_properties(eer_comms_multicast_transport PROPERTIES
  C_STANDARD 99
  C_STANDARD_REQUIRED YES
  C_EXTENSIONS NO
)
target_include_directories(eer_comms_multicast_transport PUBLIC c/include)
target_link_libraries(eer_comms_multicast_transport PUBLIC eer::comms_frame)
target_compile_options(eer_comms_multicast_transport PRIVATE ${EER_WARNINGS})

if(BUILD_TESTING)
  add_executable(eer_udp_test_codec tests/c/test_udp_codec.c)
  set_target_properties(eer_udp_test_codec PROPERTIES
    C_STANDARD 99 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
  target_link_libraries(eer_udp_test_codec PRIVATE eer::comms_multicast_transport)
  target_compile_options(eer_udp_test_codec PRIVATE ${EER_WARNINGS})
  add_test(NAME eer_udp_codec COMMAND eer_udp_test_codec)

  add_executable(eer_udp_test_loopback tests/c/test_udp_loopback.c)
  set_target_properties(eer_udp_test_loopback PROPERTIES
    C_STANDARD 99 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
  target_link_libraries(eer_udp_test_loopback PRIVATE eer::comms_multicast_transport)
  target_compile_options(eer_udp_test_loopback PRIVATE ${EER_WARNINGS})
  add_test(NAME eer_udp_loopback COMMAND eer_udp_test_loopback)

  add_executable(eer_udp_interop_node tests/c/test_udp_interop_node.c)
  set_target_properties(eer_udp_interop_node PROPERTIES
    C_STANDARD 99 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
  target_link_libraries(eer_udp_interop_node PRIVATE eer::comms_FRONTEND eer::comms_multicast_transport)
  target_compile_options(eer_udp_interop_node PRIVATE ${EER_WARNINGS})
  if(TARGET eer_comms_python)
    add_dependencies(eer_udp_interop_node eer_comms_python)
  endif()

  add_test(
    NAME eer_udp_python
    COMMAND ${EER_UDP_PYTHON_CMD} -m unittest discover -s ${CMAKE_CURRENT_SOURCE_DIR}/tests/python -p test_udp.py -v
  )

  add_test(
    NAME eer_udp_interop
    COMMAND ${EER_UDP_PYTHON_CMD} -m unittest discover -s ${CMAKE_CURRENT_SOURCE_DIR}/tests/python -p test_udp_interop.py -v
  )
  set_tests_properties(eer_udp_interop PROPERTIES
    ENVIRONMENT "EER_UDP_INTEROP_NODE_BIN=$<TARGET_FILE:eer_udp_interop_node>;EER_COMMS_PY_GEN_DIR=${CMAKE_BINARY_DIR}/generated/eer_comms/python"
  )
endif()
