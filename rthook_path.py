import os, sys
extra = [os.path.dirname(sys.executable), "/opt/homebrew/bin", "/usr/local/bin"]
os.environ["PATH"] = ":".join(extra) + ":" + os.environ.get("PATH", "")
