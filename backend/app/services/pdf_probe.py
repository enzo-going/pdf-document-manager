"""Processo descartável para a primeira leitura de PDFs enviados."""

import sys


def main() -> None:
    if sys.platform != 'win32':
        import resource

        memory_limit = 512 * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (memory_limit, memory_limit))
        resource.setrlimit(resource.RLIMIT_CPU, (15, 15))

    from pypdf import PdfReader

    with open(sys.argv[1], 'rb') as source:
        reader = PdfReader(source)
        count = len(reader.pages)
        if count:
            reader.pages[0].extract_text()
    print(count)


if __name__ == '__main__':
    main()
