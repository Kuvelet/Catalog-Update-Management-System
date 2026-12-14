"""Completion recipients only. Never changes automation-failure routing."""
import ast
import os
import re

ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+\Z")

def normalize_recipients(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2000 or '\r' in value or '\n' in value:
        raise ValueError('Enter email addresses separated by semicolons or commas (maximum 2000 characters).')
    addresses = [s.strip() for s in re.split('[;,]', value)]
    if not 1 <= len(addresses) <= 50 or any(not ADDRESS.fullmatch(s) for s in addresses):
        raise ValueError('Enter valid email addresses separated by semicolons or commas (maximum 50).')
    return ';'.join(dict((s.casefold(), s) for s in addresses).values())

def configured_recipients(script):
    # Resolve only the completion list. Never execute the import module here.
    for node in ast.parse(script.read_text(encoding='utf-8-sig')).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'COMPLETED_RUN_EMAIL_RECIPIENTS' for t in node.targets):
            if isinstance(node.value, ast.Call):
                # Public source moves the mailbox list out of the deployment script.
                return normalize_recipients(os.environ.get("CATALOG_REPORT_RECIPIENTS", ""))
            return normalize_recipients(ast.literal_eval(node.value))
    raise ValueError('Completion recipients were not found in main.py.')
