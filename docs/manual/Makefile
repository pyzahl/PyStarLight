# PyStarLight user manual: make -> pystarlight_manual.pdf (LuaLaTeX, IBM Plex fonts from TeX Live)
MAIN = pystarlight_manual

all: $(MAIN).pdf

# the versions the manual describes (title page), from the one place for each
version.tex: ../../src/pystarlight/__init__.py ../../src/pystarlight/capture/version.py
	sed -nE 's/^__version__ = "([^"]*)".*/\\newcommand{\\pyversion}{\1}/p' ../../src/pystarlight/__init__.py > $@
	sed -nE 's/^CAMERA_VERSION = "([^"]*)".*/\\newcommand{\\cameraversion}{\1}/p' ../../src/pystarlight/capture/version.py >> $@
	sed -nE 's/^PLAYER_VERSION = "([^"]*)".*/\\newcommand{\\playerversion}{\1}/p' ../../src/pystarlight/capture/version.py >> $@

$(MAIN).pdf: $(MAIN).tex $(wildcard ch_*.tex) version.tex $(wildcard figures/*)
	latexmk -lualatex -interaction=nonstopmode -halt-on-error $(MAIN).tex

clean:
	latexmk -c $(MAIN).tex
	rm -f version.tex

.PHONY: all clean
