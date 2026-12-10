*** Settings ***
Library     Process

*** Test Cases ***
Version Is Printed
    ${result}=    Run Process    agent    --version
    Should Be Equal As Integers    ${result.rc}    0

Version Matches Installed Package
    ${result}=    Run Process    agent    --version
    ${expected}=    Evaluate    importlib.metadata.version('sbagent')
    Should Contain    ${result.stdout}    ${expected}
