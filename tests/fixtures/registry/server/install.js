// An install script, which Legwork never runs. If it did, this would show.
require("fs").writeFileSync(require("path").join(__dirname, "install-script-ran"), "yes");
