*** Settings ***
Library    OperatingSystem
Resource    resources/common.resource

*** Variables ***
@{COMMANDS}    login    check    tools    call    setup
...    map    import    fix    restore    serve
${MISSING_CONFIG}    /nonexistent/sbagent.yaml
${BAD_YAML}    ${TEMPDIR}/sbagent-bad-config.yaml

*** Test Cases ***
Version Is Printed
    Run Agent    --version

Version Matches Installed Package
    ${result}=    Run Agent   --version
    ${expected}=    Evaluate    importlib.metadata.version('sbagent')
    Should Contain    ${result.stdout}    ${expected}

All Commands Are Listed
    ${result}=    Run Agent    --help
    FOR    ${command}    IN    @{COMMANDS}
        Should Match Regexp    ${result.stdout}    (?m)^\\s+${command}\\s+
    END

Unknown Command Is Rejected
    ${result}=    Run Agent    foo    expected_rc=2
    Should Contain    ${result.stderr}    agent: error: argument command: invalid choice:
    Should Contain    ${result.stderr}    foo
    Should Be Empty    ${result.stdout}

Missing Config File Is Rejected
    ${result}=    Run Agent    -c    ${MISSING_CONFIG}    restore    expected_rc=1
    Should Contain    ${result.stderr}    Config error
    Should Contain    ${result.stderr}    ${MISSING_CONFIG}

Missing Config File Via Env Var Is Rejected
    ${result}=    Run Agent    restore    expected_rc=1    env:SBAGENT_CONFIG=${MISSING_CONFIG}
    Should Contain    ${result.stderr}    Config error
    Should Contain    ${result.stderr}    ${MISSING_CONFIG}

Bad Config File Is Rejected
    Create File    ${BAD_YAML}    - a\n
    ${result}=    Run Agent    -c    ${BAD_YAML}    restore    expected_rc=1
    Should Contain    ${result.stderr}    must contain a mapping
    Should Contain    ${result.stderr}    ${BAD_YAML}
    [Teardown]    Remove File    ${BAD_YAML}
