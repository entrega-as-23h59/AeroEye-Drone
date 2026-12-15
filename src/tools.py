import os
import sys


class bcolors:
    HEADER = '\033[95m'
    OKBLUE = '\033[94m'
    OKCYAN = '\033[96m'
    OKGREEN = '\033[92m'
    WARNING = '\033[93m'
    FAIL = '\033[91m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'
    UNDERLINE = '\033[4m'


_USE_COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ


def print_colored(message: str, color: str):
    if _USE_COLOR and color:
        print(f"{color}{message}{bcolors.ENDC}")
    else:
        print(message)


def print_info(message: str):
    print_colored(f"[+] {message}", bcolors.OKGREEN)


def print_warning(message: str):
    print_colored(f"[!] {message}", bcolors.WARNING)


def print_error(message: str):
    print_colored(f"[-] {message}", bcolors.FAIL)
