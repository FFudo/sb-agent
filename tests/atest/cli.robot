*** Settings ***
Library     Process

*** Variables ***
@{COMMANDS}    login    check    tools    call    setup
...    map    import    fix    restore    serve

*** Test Cases ***
Version Is Printed
    ${result}=    Run Process    agent    --version
    Should Be Equal As Integers    ${result.rc}    0

Version Matches Installed Package
    ${result}=    Run Process    agent    --version
    ${expected}=    Evaluate    importlib.metadata.version('sbagent')
    Should Contain    ${result.stdout}    ${expected}

All Commands Are Listed
    ${result}=    Run Process    agent    --help
    Should Be Equal As Integers    ${result.rc}    0
    FOR    ${command}    IN    @{COMMANDS}
        Should Match Regexp    ${result.stdout}    (?m)^\\s+${command}\\s+
    END

Unknown Command Is Rejected
    ${result}=    Run Process    agent    foo
    Should Be Equal As Integers    ${result.rc}    2
    Should Contain    ${result.stderr}    agent: error: argument command: invalid choice:
    Should Contain    ${result.stderr}    foo
    Should Be Empty    ${result.stdout}
