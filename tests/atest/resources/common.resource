*** Settings ***
Library    Process

*** Keywords ***
Run Agent
    [Arguments]    @{args}    ${expected_rc}=0    &{config}
    ${result}=    Run Process    agent    @{args}    cwd=${TEMPDIR}    &{config}
    Should Be Equal As Integers    ${result.rc}    ${expected_rc}
    RETURN    ${result}
