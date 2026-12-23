#@ File (label="The review folder of a micro-SAM run (<run>/review)", style="directory", persist=true) reviewDir
#@ String (label="Your initials", persist=true) reviewer
#@ Boolean (label="Review tiles that are already reviewed again", value=false, persist=false) redo
#@ Boolean (value=false, visibility=INVISIBLE, persist=false) simulate

/*
 * Review micro-SAM counts in Fiji by correcting points, one queued tile or field at a time.
 * The same review folder can be reviewed in napari instead (scripts/review_napari.py); this is
 * the quicker route when only the number of cells matters, not their outlines.
 *
 * For every tile in <review>/queue.csv (written by `python scripts/review.py queue <run>`):
 *   - opens images/<code>.tif with
 *       white box        the counting area: only points inside it are counted
 *       yellow points    one per cell micro-SAM counted (the editable selection)
 *       cyan crosses     objects micro-SAM was unsure about (clusters, dim): add a point on
 *                        each real cell in them
 *       yellow arrow     fields runs: points towards the clover centre (ONH), with the distance
 *   - the reviewer corrects the points with the Multi-point tool:
 *       click            add a missed cell
 *       Alt + click      remove a point that is not a cell
 *       drag             move a point
 *   - "Save and next" writes points/<code>.csv and a line in fiji_log.csv; "Skip" leaves the
 *     tile; "Stop reviewing" ends the session. Progress is kept, so a session can be resumed.
 *
 * Then, in a terminal: `python scripts/review.py count <run>` turns the points into counts
 * (counts/image_counts_reviewed.csv, and counts/field_counts.csv for a fields run).
 *
 * Install: copy this file to Fiji.app/scripts/Plugins/RGC/Review_Fields.groovy and restart Fiji;
 * it then appears as Plugins > RGC > Review Fields. It can also be opened and run from File > Open.
 */

import ij.IJ
import ij.gui.Arrow
import ij.gui.NonBlockingGenericDialog
import ij.gui.Overlay
import ij.gui.PointRoi
import ij.gui.Roi
import ij.gui.TextRoi
import ij.gui.YesNoCancelDialog
import java.awt.Color
import java.awt.Font

def rdir = reviewDir
def queueFile = new File(rdir, "queue.csv")
if (!queueFile.exists()) {
    def msg = "No queue.csv in\n${rdir}\n\nMake one first: python scripts/review.py queue <run folder>"
    if (simulate) { println msg; System.exit(1) } else { IJ.error("RGC review", msg); return }
}

// ---------------- small CSV helpers (the files are written by review.py: no commas in values)
List<Map> readCsv(File f) {
    if (!f.exists()) return []
    def lines = f.readLines().findAll { it.trim() }
    if (!lines) return []
    def head = lines[0].split(",", -1)*.trim()
    return lines.drop(1).collect { line ->
        def p = line.split(",", -1)
        def m = [:]
        head.eachWithIndex { h, i -> m[h] = i < p.length ? p[i].replaceAll(/^"|"$/, "") : "" }
        m
    }
}
def num = { v, d = 0.0d -> try { Double.parseDouble((v ?: "").toString()) } catch (e) { d } }
def truthy = { v -> (v ?: "").toString().toLowerCase() in ["true", "1", "yes"] }
def csvSafe = { String s -> (s ?: "").replace(",", ";").replace("\n", " ").trim() }

def queue = readCsv(queueFile)
def logFile = new File(rdir, "fiji_log.csv")
def logHeader = "code,sample,image,tile,reviewer,saved_at,seconds,auto_cells,removed,added,final_cells,note"
if (!logFile.exists()) logFile.text = logHeader + "\n"
def done = readCsv(logFile)*.code as Set
def skipped = readCsv(new File(rdir, "skip.csv"))*.code as Set     // `python scripts/review.py skip`
def todo = queue.findAll { !skipped.contains(it.code) && (redo || !done.contains(it.code)) }
if (!todo) {
    if (simulate) { println "nothing to review"; System.exit(0) }
    IJ.showMessage("RGC review", "Nothing to review: every queued tile is already reviewed.")
    return
}
def pointsDir = new File(rdir, "points")
pointsDir.mkdirs()

PointRoi makePoints(List<double[]> pts, Color c) {
    def pr = new PointRoi()
    pts.each { pr.addPoint((double) it[0], (double) it[1]) }
    pr.setPointType(PointRoi.DOT)
    pr.setSize(3)
    pr.setStrokeColor(c)
    pr.setFillColor(c)
    return pr
}

List<double[]> pointsOf(Roi r) {
    if (!(r instanceof PointRoi)) return null
    def fp = r.getFloatPolygon()
    return (0..<fp.npoints).collect { [fp.xpoints[it], fp.ypoints[it]] as double[] }
}

boolean near(double[] a, double[] b) { Math.abs(a[0] - b[0]) < 0.75 && Math.abs(a[1] - b[1]) < 0.75 }

def instructions = """Correct the yellow points so that every RGC in the white box has exactly one point.

   Click on a cell                 add a missed cell
   Alt + click on a point          remove a point that is not a cell
   (on a Mac: Option + click)
   Drag a point                    move it

Cyan crosses: objects micro-SAM was unsure about (touching cells, dim objects).
Add a point on each real cell in them. Points outside the white box are not counted.
Zoom with + and -, pan by holding the space bar and dragging.
Brightness: Image > Adjust > Brightness/Contrast (does not change the data)."""

int saved = 0
for (int k = 0; k < todo.size(); k++) {
    def q = todo[k]
    def code = q.code
    double x0 = num(q.x0), y0 = num(q.y0)
    def imp = IJ.openImage(new File(rdir, "images/${code}.tif").absolutePath)
    if (imp == null) { IJ.log("Could not open images/${code}.tif"); continue }

    // automatic cells, in window pixels
    def cells = readCsv(new File(rdir, "auto/${code}.csv"))
    def statusOf = { c -> c.status ?: (c.reason ? "" : "counted") }
    def auto = cells.findAll { statusOf(it) == "counted" && truthy(it.in_core) }
                    .collect { [num(it.x_px) - x0, num(it.y_px) - y0] as double[] }
    def unsure = cells.findAll { statusOf(it) in ["review_cluster", "review_dim"] && truthy(it.in_core) }
                      .collect { [num(it.x_px) - x0, num(it.y_px) - y0] as double[] }
    def prevFile = new File(pointsDir, "${code}.csv")
    def start = prevFile.exists() ? readCsv(prevFile).collect { [num(it.x_px) - x0, num(it.y_px) - y0] as double[] } : auto

    // overlay: counting area, unsure objects, arrow to the clover centre
    def ov = new Overlay()
    def cx0 = num(q.core_x0) - x0, cy0 = num(q.core_y0) - y0
    def box = new Roi(cx0, cy0, num(q.core_x1) - num(q.core_x0), num(q.core_y1) - num(q.core_y0))
    box.setStrokeColor(Color.WHITE); box.setStrokeWidth(2); ov.add(box)
    if (unsure) {
        def u = makePoints(unsure, Color.CYAN); u.setPointType(PointRoi.CROSS); u.setSize(3); ov.add(u)
    }
    if ((q.onh_x ?: "").trim()) {
        double mx = cx0 + (num(q.core_x1) - num(q.core_x0)) / 2, my = cy0 + (num(q.core_y1) - num(q.core_y0)) / 2
        double ox = num(q.onh_x) - x0, oy = num(q.onh_y) - y0
        double dx = ox - mx, dy = oy - my, d = Math.hypot(dx, dy)
        if (d >= 1) {
            double hw = (num(q.core_x1) - num(q.core_x0)) / 2, hh = (num(q.core_y1) - num(q.core_y0)) / 2
            double f = Math.min(1.0d, Math.min(dx ? hw / Math.abs(dx) : 1e9d, dy ? hh / Math.abs(dy) : 1e9d))
            def arrow = new Arrow(mx, my, mx + dx * f, my + dy * f)
            arrow.setStrokeColor(Color.YELLOW); arrow.setStrokeWidth(3); arrow.setHeadSize(12)
            ov.add(arrow)
            double um = num(q.um_per_px, 0.0d)
            def label = um > 0 ? String.format(Locale.US, "ONH %.2f mm", d * um / 1000) : "ONH"
            def t = new TextRoi(mx + dx * f * 0.55, my + dy * f * 0.55, label, new Font("SansSerif", Font.BOLD, 16))
            t.setStrokeColor(Color.YELLOW); ov.add(t)
        }
    }
    imp.setOverlay(ov)
    def title = "${code}" + ((q.field ?: "") ? "  field ${q.field} (${q.region})" : "") + "  (${k + 1} of ${todo.size()})"
    long t0 = System.currentTimeMillis()
    String note = ""
    List<double[]> fin

    if (simulate) {
        // test mode: remove the first automatic point and add one in the middle of the box
        fin = start.drop(Math.min(1, start.size())) +
              [[cx0 + (num(q.core_x1) - num(q.core_x0)) / 2, cy0 + (num(q.core_y1) - num(q.core_y0)) / 2] as double[]]
    } else {
        imp.setTitle(title)
        imp.show()
        IJ.setTool("multipoint")
        imp.setRoi(makePoints(start, Color.YELLOW))
        def action = null
        while (true) {
            def gd = new NonBlockingGenericDialog("Review ${title}")
            gd.addMessage("${start.size()} points to start with (${auto.size()} counted automatically, " +
                          "${unsure.size()} unsure objects).\n\n" + instructions)
            gd.addStringField("Note (optional)", "", 40)
            gd.enableYesNoCancel("Save and next", "Skip this tile")
            gd.setCancelLabel("Stop reviewing")
            gd.showDialog()
            if (gd.wasCanceled()) { action = "stop"; break }
            note = gd.getNextString()
            if (!gd.wasOKed()) { action = "skip"; break }
            fin = pointsOf(imp.getRoi())
            if (fin != null) { action = "save"; break }
            def yn = new YesNoCancelDialog(IJ.getInstance(), "Points missing",
                    "The point selection was lost (another tool or a click outside the image may have cleared it).\n\n" +
                    "Yes: put back the points from the start of this tile and keep reviewing.\n" +
                    "No: save this tile with zero cells.")
            if (yn.yesPressed()) { IJ.setTool("multipoint"); imp.setRoi(makePoints(start, Color.YELLOW)); continue }
            if (yn.cancelPressed()) continue
            fin = []; action = "save"; break
        }
        if (action != "save") {
            imp.changes = false; imp.close()
            if (action == "stop") break
            continue
        }
    }

    // which final points are automatic cells left in place
    def used = new boolean[auto.size()]
    def origin = fin.collect { p ->
        int hit = -1
        for (int j = 0; j < auto.size(); j++) if (!used[j] && near(auto[j], p)) { hit = j; break }
        if (hit >= 0) { used[hit] = true; "auto" } else "added"
    }
    def inBox = { double[] p -> p[0] >= cx0 && p[0] < num(q.core_x1) - x0 && p[1] >= cy0 && p[1] < num(q.core_y1) - y0 }
    int finalCells = 0, kept = 0
    fin.eachWithIndex { p, i -> if (inBox(p)) { finalCells++; if (origin[i] == "auto") kept++ } }

    def sb = new StringBuilder("x_px,y_px,origin\n")
    fin.eachWithIndex { p, i -> sb << String.format(Locale.US, "%.2f,%.2f,%s\n", p[0] + x0, p[1] + y0, origin[i]) }
    prevFile.text = sb.toString()
    double secs = (System.currentTimeMillis() - t0) / 1000.0
    logFile.append(String.format(Locale.US, "%s,%s,%s,%s,%s,%s,%.0f,%d,%d,%d,%d,%s\n", code, q.sample, q.image,
            q.tile, csvSafe(reviewer), new Date().format("yyyy-MM-dd HH:mm:ss"), secs, auto.size(),
            auto.size() - kept, finalCells - kept, finalCells, csvSafe(note)))
    imp.changes = false
    imp.close()
    saved++
    IJ.log(String.format("%s %s: %d automatic, %d final", code, q.tile, auto.size(), finalCells))
}

def total = queue.size(), nRev = readCsv(logFile)*.code.unique().size()
def msg = "Reviewed this session: ${saved}\nReviewed in total: ${nRev} of ${total} tiles\n\n" +
          "Next: python scripts/review.py count <run folder>"
if (simulate) { println msg; System.exit(0) } else IJ.showMessage("RGC review", msg)
