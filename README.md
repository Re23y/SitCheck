# SitCheck

SitCheck is a small Python-based utility for checking whether websites are available. It uses `sitcheck.py` to send a request to each target and report whether the site is reachable.

## Requirements

- Python 3
- Internet access
- Any third-party Python packages imported by `sitcheck.py`

## Getting Started

1. Open a terminal in the project directory.
2. Install any dependencies used by the script if needed.

```bash
pip install requests beautifulsoup4
```

3. Run the checker:

```bash
python sitcheck.py -i {filename}
```

On macOS or Linux, you may need to use:

```bash
python3 sitcheck.py -i {filename}
```

## Configuration

Configuration can be managed through the command line. Use --help to view all arguments. 

## Output

SitCheck prints the result of each request to the terminal, making it easy to see whether a website responded successfully or could not be reached. You can also use -o or --output with a filename to have it saved to either an txt, md, json, or csv file.

## Troubleshooting

- Check that your computer is connected to the internet.
- Verify that a firewall or proxy is not blocking the request.
- Make sure all required Python packages are installed.
