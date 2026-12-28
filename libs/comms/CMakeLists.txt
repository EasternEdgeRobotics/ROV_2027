# eer_comms: pure transport-agnostic CAN pack/unpack, MIA, and gateway core.
# Independent of SDL, ImGui, GStreamer, and any network/socket transport.

if(CMAKE_SOURCE_DIR STREQUAL CMAKE_CURRENT_SOURCE_DIR)
  cmake_minimum_required(VERSION 3.25)
  project(eer_comms LANGUAGES C CXX)
  set(CMAKE_CXX_STANDARD 20)
  set(CMAKE_CXX_STANDARD_REQUIRED YES)
  set(CMAKE_CXX_EXTENSIONS NO)
  if(CMAKE_CXX_COMPILER_ID MATCHES "GNU|Clang")
    set(EER_WARNINGS -Wall -Wextra -Wpedantic)
  endif()
  include(CTest)
endif()

find_program(EER_UV uv)
if(EER_UV)
  set(EER_COMMS_PYTHON_CMD ${EER_UV} run --project ${CMAKE_CURRENT_SOURCE_DIR} --frozen python
    CACHE INTERNAL "Python command for eer_comms code generation and tests")
  message(STATUS "eer_comms Python runner: ${EER_UV} run --project ${CMAKE_CURRENT_SOURCE_DIR}")
else()
  find_package(Python3 3.10 REQUIRED COMPONENTS Interpreter)
  set(EER_COMMS_PYTHON_CMD ${Python3_EXECUTABLE}
    CACHE INTERNAL "Python command for eer_comms code generation and tests")
  message(STATUS "eer_comms Python runner: ${Python3_EXECUTABLE} (uv not found)")
endif()

add_library(eer_comms_frame INTERFACE)
add_library(eer::comms_frame ALIAS eer_comms_frame)
target_include_directories(eer_comms_frame INTERFACE c/include)

set(EER_COMMS_GEN_DEPS
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/__init__.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/ir.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/schema.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/routing.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/parser.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/cli.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/__init__.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/base.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/c.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/dbc.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/html.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/python.py
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/base.html.j2
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/bus.html.j2
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/enums.html.j2
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/index.html.j2
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/message.html.j2
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/node.html.j2
  ${CMAKE_CURRENT_SOURCE_DIR}/generator/emitters/templates/style.css
  CACHE INTERNAL "eer_comms code generator source dependencies"
)

# Generates eer_comms_<NODE>.{h,c} at build time and defines eer::comms_<NODE>.
# Safe to call from any subdirectory (uses CMAKE_CURRENT_FUNCTION_LIST_DIR).
function(eer_comms_add_node NODE)
  cmake_parse_arguments(ARG "" "SCHEMA;OUT_DIR" "" ${ARGN})
  set(COMMS_ROOT ${CMAKE_CURRENT_FUNCTION_LIST_DIR})
  if(NOT ARG_SCHEMA)
    set(ARG_SCHEMA ${COMMS_ROOT}/schemas/rov.json)
  endif()
  if(NOT ARG_OUT_DIR)
    set(ARG_OUT_DIR ${CMAKE_BINARY_DIR}/generated/eer_comms/c)
  endif()
  file(MAKE_DIRECTORY ${ARG_OUT_DIR})

  string(TOLOWER ${NODE} NODE_LOWER)
  set(TARGET eer_comms_${NODE})
  set(OUT_H ${ARG_OUT_DIR}/eer_comms_${NODE_LOWER}.h)
  set(OUT_C ${ARG_OUT_DIR}/eer_comms_${NODE_LOWER}.c)

  add_custom_command(
    OUTPUT ${OUT_H} ${OUT_C}
    COMMAND ${EER_COMMS_PYTHON_CMD} -m generator.cli
      --schema ${ARG_SCHEMA}
      --target c
      --node ${NODE}
      --out-dir ${ARG_OUT_DIR}
    WORKING_DIRECTORY ${COMMS_ROOT}
    DEPENDS ${ARG_SCHEMA} ${EER_COMMS_GEN_DEPS}
    COMMENT "Generating C99 comms code for node '${NODE}'"
    VERBATIM
  )

  add_library(${TARGET} STATIC ${OUT_C} ${OUT_H})
  add_library(eer::comms_${NODE} ALIAS ${TARGET})
  set_target_properties(${TARGET} PROPERTIES
    C_STANDARD 99
    C_STANDARD_REQUIRED YES
    C_EXTENSIONS NO
  )
  target_include_directories(${TARGET} PUBLIC ${ARG_OUT_DIR})
  target_link_libraries(${TARGET} PUBLIC eer::comms_frame)
  target_compile_options(${TARGET} PRIVATE ${EER_WARNINGS})
  if(UNIX AND NOT APPLE)
    target_link_libraries(${TARGET} PRIVATE m)
  endif()
endfunction()

eer_comms_add_node(FRONTEND)
eer_comms_add_node(ROVCORE)
eer_comms_add_node(ESCBOARD)

set(EER_COMMS_PY_GEN_DIR ${CMAKE_BINARY_DIR}/generated/eer_comms/python)
file(MAKE_DIRECTORY ${EER_COMMS_PY_GEN_DIR})
set(EER_COMMS_PY_OUTPUTS
  ${EER_COMMS_PY_GEN_DIR}/eer_comms_frontend.py
  ${EER_COMMS_PY_GEN_DIR}/eer_comms_rovcore.py
  ${EER_COMMS_PY_GEN_DIR}/eer_comms_escboard.py
  ${EER_COMMS_PY_GEN_DIR}/eer_comms_powerboard.py
  ${EER_COMMS_PY_GEN_DIR}/eer_comms_sensorboard.py
  ${EER_COMMS_PY_GEN_DIR}/eer_comms_manipulator.py
)
add_custom_command(
  OUTPUT ${EER_COMMS_PY_OUTPUTS}
  COMMAND ${EER_COMMS_PYTHON_CMD} -m generator.cli
    --schema ${CMAKE_CURRENT_SOURCE_DIR}/schemas/rov.json
    --target python
    --out-dir ${EER_COMMS_PY_GEN_DIR}
  WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
  DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/schemas/rov.json ${EER_COMMS_GEN_DEPS}
  COMMENT "Generating typed Python comms modules"
  VERBATIM
)
add_custom_target(eer_comms_python ALL DEPENDS ${EER_COMMS_PY_OUTPUTS})

set(EER_COMMS_DBC_GEN_DIR ${CMAKE_BINARY_DIR}/generated/eer_comms/dbc)
file(MAKE_DIRECTORY ${EER_COMMS_DBC_GEN_DIR})
set(EER_COMMS_DBC_OUTPUTS
  ${EER_COMMS_DBC_GEN_DIR}/tether.dbc
  ${EER_COMMS_DBC_GEN_DIR}/internalcan.dbc
  ${EER_COMMS_DBC_GEN_DIR}/sensorcan.dbc
)
add_custom_command(
  OUTPUT ${EER_COMMS_DBC_OUTPUTS}
  COMMAND ${EER_COMMS_PYTHON_CMD} -m generator.cli
    --schema ${CMAKE_CURRENT_SOURCE_DIR}/schemas/rov.json
    --target dbc
    --out-dir ${EER_COMMS_DBC_GEN_DIR}
  WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
  DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/schemas/rov.json ${EER_COMMS_GEN_DEPS}
  COMMENT "Generating per-bus DBC files"
  VERBATIM
)
add_custom_target(eer_comms_dbc ALL DEPENDS ${EER_COMMS_DBC_OUTPUTS})

set(EER_COMMS_HTML_GEN_DIR ${CMAKE_BINARY_DIR}/generated/eer_comms/html)
file(MAKE_DIRECTORY ${EER_COMMS_HTML_GEN_DIR})
set(EER_COMMS_HTML_OUTPUTS
  ${EER_COMMS_HTML_GEN_DIR}/index.html
  ${EER_COMMS_HTML_GEN_DIR}/style.css
  ${EER_COMMS_HTML_GEN_DIR}/enums.html
)
add_custom_command(
  OUTPUT ${EER_COMMS_HTML_OUTPUTS}
  COMMAND ${EER_COMMS_PYTHON_CMD} -m generator.cli
    --schema ${CMAKE_CURRENT_SOURCE_DIR}/schemas/rov.json
    --target html
    --out-dir ${EER_COMMS_HTML_GEN_DIR}
  WORKING_DIRECTORY ${CMAKE_CURRENT_SOURCE_DIR}
  DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/schemas/rov.json ${EER_COMMS_GEN_DEPS}
  COMMENT "Generating HTML network documentation bundle"
  VERBATIM
)
add_custom_target(eer_comms_html ALL DEPENDS ${EER_COMMS_HTML_OUTPUTS})

if(BUILD_TESTING)
  set(_TEST_PAIRS "FRONTEND:frontend" "ROVCORE:rov_core" "ESCBOARD:esc_board")
  foreach(pair ${_TEST_PAIRS})
    string(REPLACE ":" ";" pair_list ${pair})
    list(GET pair_list 0 node)
    list(GET pair_list 1 test_name)
    add_executable(eer_comms_test_${test_name} tests/c/test_${test_name}.c)
    set_target_properties(eer_comms_test_${test_name} PROPERTIES
      C_STANDARD 99 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
    target_link_libraries(eer_comms_test_${test_name} PRIVATE eer::comms_${node})
    target_compile_options(eer_comms_test_${test_name} PRIVATE ${EER_WARNINGS})
    add_test(NAME eer_comms_${test_name} COMMAND eer_comms_test_${test_name})
  endforeach()

  add_executable(eer_comms_test_cpp tests/c/test_cpp_compat.cpp)
  target_link_libraries(eer_comms_test_cpp PRIVATE eer::comms_FRONTEND)
  target_compile_options(eer_comms_test_cpp PRIVATE ${EER_WARNINGS})
  add_test(NAME eer_comms_cpp_compat COMMAND eer_comms_test_cpp)

  set(_EDGE_OUT_DIR ${CMAKE_BINARY_DIR}/generated/eer_comms_edge/c)
  eer_comms_add_node(EDGEALPHA SCHEMA ${CMAKE_CURRENT_SOURCE_DIR}/tests/edge_cases.json OUT_DIR ${_EDGE_OUT_DIR})
  eer_comms_add_node(EDGEHUB SCHEMA ${CMAKE_CURRENT_SOURCE_DIR}/tests/edge_cases.json OUT_DIR ${_EDGE_OUT_DIR})
  eer_comms_add_node(EDGESINK SCHEMA ${CMAKE_CURRENT_SOURCE_DIR}/tests/edge_cases.json OUT_DIR ${_EDGE_OUT_DIR})

  add_executable(eer_comms_test_edge_cases tests/c/test_edge_cases.c)
  set_target_properties(eer_comms_test_edge_cases PROPERTIES
    C_STANDARD 99 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
  target_link_libraries(eer_comms_test_edge_cases PRIVATE eer::comms_EDGEALPHA)
  target_compile_options(eer_comms_test_edge_cases PRIVATE ${EER_WARNINGS})
  add_test(NAME eer_comms_edge_cases COMMAND eer_comms_test_edge_cases)

  add_executable(eer_comms_test_edge_hub tests/c/test_edge_hub.c)
  set_target_properties(eer_comms_test_edge_hub PROPERTIES
    C_STANDARD 99 C_STANDARD_REQUIRED YES C_EXTENSIONS NO)
  target_link_libraries(eer_comms_test_edge_hub PRIVATE eer::comms_EDGEHUB)
  target_compile_options(eer_comms_test_edge_hub PRIVATE ${EER_WARNINGS})
  add_test(NAME eer_comms_edge_hub COMMAND eer_comms_test_edge_hub)

  add_executable(eer_comms_test_cpp_enum tests/c/test_cpp_enum.cpp)
  target_link_libraries(eer_comms_test_cpp_enum PRIVATE eer::comms_EDGEALPHA)
  target_compile_options(eer_comms_test_cpp_enum PRIVATE ${EER_WARNINGS})
  add_test(NAME eer_comms_cpp_enum COMMAND eer_comms_test_cpp_enum)

  add_test(
    NAME eer_comms_generator_py
    COMMAND ${EER_COMMS_PYTHON_CMD} -m unittest discover -s ${CMAKE_CURRENT_SOURCE_DIR}/tests/generator -v
  )
  add_test(
    NAME eer_comms_python
    COMMAND ${EER_COMMS_PYTHON_CMD} -m unittest discover -s ${CMAKE_CURRENT_SOURCE_DIR}/tests/python -v
  )
  set_tests_properties(eer_comms_python PROPERTIES
    ENVIRONMENT "EER_COMMS_PY_GEN_DIR=${EER_COMMS_PY_GEN_DIR}"
  )
endif()
