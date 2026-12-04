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

## Options

	-h, --help				| show this help message and exit
	-i, --input INPUT			| CSV file containing the website addresses
	-c, --column COLUMN			| name of the column with the addresses (default: found automatically)
	-o, --output OUTPUT			| save the report to this file (.txt, .md, .json or .csv)
	-f, --format {csv,json,md,text}		| report format (default: from the file extension               
	--slow SLOW				| seconds before a site counts as slow (default 3)
	-t, --timeout TIMEOUT			| seconds to wait for a response (default 10)
	-r, --retries RETRIES			| extra attempts before a site counts as down (default 1)
	--no-links				| skip the link checks (faster)
	--max-links MAX_LINKS			| most links to check per site, 0 = all (default 100)
	--internal-only				| only check links to the same website
	-d, --delay DELAY			| seconds between requests to the same website (default 0.5)
	-w, --workers WORKERS			| how many websites to check at the same time (default 4)
	-q, --quiet				| don't show progress messages
	--no-colour				| plain text, no colours
	--no-banner				| don't show the banner
	-V, --version				| show program's version number and exit


## Troubleshooting

- Check that your computer is connected to the internet.
- Verify that a firewall or proxy is not blocking the request.
- Make sure all required Python packages are installed.
