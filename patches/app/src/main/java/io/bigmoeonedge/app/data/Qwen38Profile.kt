package io.bigmoeonedge.app.data

import android.app.ActivityManager
import android.content.Context
import android.os.Build
import java.io.File
import java.util.Locale

/**
 * Qwen3.8-Flash-Next on a 16 GB phone: what this build can read about the device, and the settings
 * that model wants before any plan is measured.
 *
 * The model is 125B total / 6B active with a 51B n-gram table that is held mmap'd and gathered a row
 * at a time (docs/android-memory.md), so the profile does not try to make it fit: it pins the dense
 * tensors that every token reads, gives the expert cache a device-sized budget, states how many of
 * the routed experts to actually run, and states the decode/prefill thread counts that were measured
 * fastest (the planner's own sweep picks 2 decode threads, which is the worst value once the cache is
 * large). Everything set here is a value the plan would otherwise have to guess before its first
 * measurement.
 *
 * Detection is best-effort strings and sysfs: nothing here is required for the app to run, and an
 * unknown SoC falls through to a generic profile that still sets the memory flags.
 */
data class Qwen38Profile(
    val socKey: String,
    val socLabel: String,
    val gpuLabel: String,
    val ramBytes: Long,
    val clusters: List<CpuCluster>,
    val notes: List<String>,
    /** The MTP head file found beside the models, or null: without it `spec=mtp` cannot load. */
    val mtpHeadPath: String? = null,
) {
    /** MemTotal in MiB, the unit the engine takes for cache floor and ceiling. */
    val ramMb: Int get() = (ramBytes / (1024L * 1024L)).toInt()

    val coreCount: Int get() = clusters.sumOf { it.cores }

    /**
     * Cores outside the slowest frequency cluster: the ones a decode step should be spread over. A
     * single-cluster device (or one whose cpufreq is unreadable) counts every core.
     */
    val fastCoreCount: Int
        get() {
            if (clusters.size < 2) return coreCount
            val slowest = clusters.minOf { it.maxKhz }
            return clusters.filter { it.maxKhz > slowest }.sumOf { it.cores }
        }

    /**
     * Expert-cache ceiling: half of RAM, in 256 MiB steps, never below 2 GiB. The cache is the one
     * budget worth spending here (docs/cache-sizing.md), but the n-gram table's page cache and the
     * pinned dense set both compete for the same RAM, so half is the line this profile draws rather
     * than the whole free pool.
     */
    val cacheCeilMb: Int
        get() = ((ramMb / 2) / 256 * 256).coerceAtLeast(2048)

    /** RAM left for the rest of the system when the cache sizes itself: 4 GiB on a 16 GB phone. */
    val cacheFloorMb: Int get() = (ramMb / 4).coerceIn(1536, 6144)

    /**
     * Expert cache to state outright when the MTP head is not loaded.
     *
     * `auto` priced 5,059 MiB on the 15.3 GB phone and decoded 2.52 tok/s; the same sweep at 7,168
     * MiB decoded 2.64 (+5%), reading 82 instead of 152 MiB/token. 7,168 evicted 40 MiB of resident
     * entries, i.e. it is the edge of what lmkd tolerates. 7,424 (2.90 tok/s) and even 8,192
     * (2.80) were measured later and survived ten minutes, but both are slower: lmkd is not the
     * limit, diminishing returns are. So take everything above an 8 GiB system reserve, round to
     * 128 MiB, and clamp to the measured range.
     */
    val cacheMb: Int
        get() = (((ramMb - 8192 + 127) / 128) * 128).coerceIn(3072, 7168)

    /**
     * Experts per token. The engine routes ten but running four of them measured 3.11 tok/s at a
     * 7,168 MiB cache, versus 2.86 at six and 2.57 at ten (+8.7% / +21%). The lossy knobs stacked
     * on six experts did not help (2.63-2.87), and MTP at six experts was inside +/-5% of `none`.
     *
     * This changes the output, so it was gated on the whole 150-item suite: 124/150 at four
     * experts, 126/150 at six and 132/150 at ten. Four is within 1.3pp of six and inside the 10pp
     * acceptance line, so the speed goes to the default profile. docs/device-notes.md section 8.
     */
    val activeExperts: Int get() = 4

    /**
     * Decode threads. With ten routed experts four was fastest (2.64 tok/s at a 7,168 MiB cache,
     * versus 1.50 at two), but this profile runs only [activeExperts], which makes decode
     * compute-bound: 4 threads decoded 3.10, 5 -> 3.48, 6 -> 3.59 and 8 -> 1.05 tok/s (eight
     * includes the slow cluster and thrashes). So use exactly the fast cores, like prefill.
     */
    val decodeThreads: Int get() = fastCoreCount.coerceAtLeast(2)

    /**
     * Prefill threads: one per fast core. Prefill is parallel across the batch, and 4 -> 6 threads
     * raised it 4.5 -> 6.1 tok/s (TTFT 115 -> 85 s on a 519-token prompt) while 8 only added heat.
     */
    val prefillThreads: Int get() = fastCoreCount.coerceAtLeast(2)

    /**
     * Expert cache to state outright when the MTP head is loaded.
     *
     * The head (2.8 GB) and its draft context (~1.3 GB) come out of the same 16 GB, so the cache has to
     * give way. Measured on a 15.3 GB phone with Q2_0 at a 4K context: 2048 MiB decodes 2.68 tok/s,
     * 2560 MiB the same 2.68, `auto` (the planner prices the head and lands at 1500) 2.54, and
     * 3072 MiB is OOM-killed mid-load. So state the budget instead of letting `auto` price it.
     *
     * Non-cache fixed cost on that device: ~3.5 GB system + ~4 GB dense + ~1.5 GB KV/compute +
     * ~4.1 GB head. Whatever RAM is left over is the cache, rounded to 128 MiB and clamped to the
     * range that was measured safe.
     */
    val mtpCacheMb: Int
        get() = (((ramMb - 13312 + 127) / 128) * 128).coerceIn(1536, 2560)

    /**
     * The settings card: key, the engine's own label, and the value. Kept as a list so the screen can
     * show exactly what a tap writes, in the same order as Settings groups it.
     *
     * [mtp] adds the speculative trio. It is written only when the head file was found: a `spec=mtp`
     * with no head fails the load, and the card cannot invent a path.
     */
    fun settings(pinned: Boolean, mtp: Boolean = false): List<ProfileSetting> {
        val mtpOn = mtp && mtpHeadPath != null
        val values = mutableListOf(
            ProfileSetting(
                "dense-weights", "Dense weights",
                if (pinned) "pinned" else "anon",
                if (pinned) "kept out of zram" else "copied, reclaimable",
            ),
            ProfileSetting(
                "cache-mb", "Expert cache",
                if (mtpOn) mtpCacheMb else cacheMb,
                if (mtpOn) "the head and its draft context take the rest" else "sized once at load",
            ),
            ProfileSetting("cache-floor-mb", "Cache: RAM to leave", cacheFloorMb, "MiB for the system"),
            ProfileSetting("cache-ceil-mb", "Cache: ceiling", cacheCeilMb, "MiB upper bound"),
            // Both are stated because /api/config is a partial update: a value left over from a
            // sweep (threads=6 survived a whole sweep once) would otherwise apply silently.
            ProfileSetting("threads", "Decode threads", decodeThreads, "fast cores; 6 measured 3.59 tok/s"),
            ProfileSetting("threads-batch", "Prefill threads", prefillThreads, "one per fast core"),
            // Output-changing on purpose. four experts measured fastest; six / ten are slower,
            // and the lossy knobs that promise the same savings made the decode slower on top.
            // `/api/config` is a partial update, so this key must be stated on every apply.
            ProfileSetting("n-expert-used", "Experts per token", activeExperts, "4 measured fastest; output changes"),
            ProfileSetting("ctx-size", "Context", 4096, "tokens"),
            ProfileSetting("release-mmap", "Unmap the file after load", true, "needs dense copied or pinned"),
        )
        if (mtpOn) {
            values += ProfileSetting("spec", "Speculative drafts", "mtp", "verified, output unchanged")
            // Width 1, not 2. A prose prompt accepted 83% of single drafts (+5% on a phone that
            // reads every expert from flash) but only 57% of pairs, where the extra reads cost
            // more than the discarded compute saves (-15%). Width 2 wins only on output the head
            // can predict almost perfectly (+31% on formulaic text). docs/tuning.md section 3.
            values += ProfileSetting("draft", "Draft width", 1, "tokens per verify decode")
            values += ProfileSetting("mtp-head", "MTP head file", mtpHeadPath, "read from storage")
        } else {
            // Written even when the switch is off: `spec` persists on the server, so a load made
            // while the switch was on would otherwise keep drafting after it is turned off, and
            // apply with the switch off would silently keep the old behaviour.
            values += ProfileSetting("spec", "Speculative drafts", "none", "one token per decode")
            if (mtpHeadPath != null) {
                values += ProfileSetting("mtp-head", "MTP head file", "", "unset: not loaded")
            }
        }
        return values
    }

    fun settingsMap(pinned: Boolean, mtp: Boolean = false): Map<String, Any?> =
        settings(pinned, mtp).associate { it.key to it.value }

    companion object {
        /** Reads the device; safe to call from a composable, it touches only sysfs and the AM. */
        fun detect(context: Context): Qwen38Profile {
            val ram = totalRamBytes(context)
            val clusters = cpuClusters()
            val head = findMtpHead(context)
            val hay = listOf(
                socModel(), socManufacturer(),
                Build.HARDWARE, Build.BOARD, Build.DEVICE, Build.MODEL,
            ).joinToString(" ").lowercase(Locale.ROOT)
            return when {
                "xring" in hay || "o1" in hay -> Qwen38Profile(
                    socKey = "xring-o1",
                    socLabel = "XRING O1",
                    gpuLabel = "Immortalis-G925 (Vulkan)",
                    ramBytes = ram,
                    clusters = clusters,
                    notes = listOf("No Hexagon: the GPU path is Vulkan. Leave the backend to the planner."),
                    mtpHeadPath = head,
                )
                "sm8650" in hay || "pineapple" in hay -> Qwen38Profile(
                    socKey = "sd8g3",
                    socLabel = "Snapdragon 8 Gen 3",
                    gpuLabel = "Adreno 750 (OpenCL/Vulkan, Hexagon HTP)",
                    ramBytes = ram,
                    clusters = clusters,
                    notes = listOf("Hexagon HTP v75 is present; the planner decides whether a layer goes there."),
                    mtpHeadPath = head,
                )
                else -> Qwen38Profile(
                    socKey = "generic",
                    socLabel = (Build.SOC_MODEL.takeIf { it.isNotBlank() } ?: Build.HARDWARE).ifBlank { "Unknown SoC" },
                    gpuLabel = "the planner picks the backend",
                    ramBytes = ram,
                    clusters = clusters,
                    notes = listOf("SoC not recognised by name: the memory settings still apply, tuning is left to the planner."),
                    mtpHeadPath = head,
                )
            }
        }

        /**
         * The MTP head beside the models: the catalog's `mtp-*.gguf`, whichever directory it was
         * pushed or downloaded into. A directory one level deep is looked at too, because downloads
         * land in per-model folders. Nothing here opens the file.
         */
        private fun findMtpHead(context: Context): String? {
            val roots = buildList {
                add(ModelManager.internalModelsDir(context))
                addAll(ModelManager.scanDirs(context))
            }.distinct()
            val files = roots.flatMap { root ->
                runCatching {
                    root.listFiles().orEmpty().flatMap { f ->
                        if (f.isDirectory) f.listFiles().orEmpty().toList() else listOf(f)
                    }
                }.getOrDefault(emptyList())
            }
            return files
                .filter { it.isFile && it.name.endsWith(".gguf", ignoreCase = true) }
                .filter { it.name.contains("mtp", ignoreCase = true) }
                .maxByOrNull { it.length() }
                ?.absolutePath
        }

        // Build.SOC_MODEL landed in API 31; this app runs on 29, where reading it would throw.
        private fun socModel(): String =
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) Build.SOC_MODEL else ""

        private fun socManufacturer(): String =
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) Build.SOC_MANUFACTURER else ""

        private fun totalRamBytes(context: Context): Long {
            val am = context.getSystemService(Context.ACTIVITY_SERVICE) as? ActivityManager
            val mi = ActivityManager.MemoryInfo()
            am?.getMemoryInfo(mi)
            if (mi.totalMem > 0) return mi.totalMem
            // Fallback: MemTotal from /proc/meminfo, in kB.
            return runCatching {
                File("/proc/meminfo").useLines { lines ->
                    lines.firstOrNull { it.startsWith("MemTotal:") }
                        ?.filter { it.isDigit() }?.toLong()?.times(1024)
                }
            }.getOrNull() ?: 0L
        }

        /** Frequency clusters, fastest first: how many cores and how fast the top of each runs. */
        private fun cpuClusters(): List<CpuCluster> {
            val cpus = File("/sys/devices/system/cpu").listFiles()
                ?.filter { it.name.matches(Regex("cpu\\d+")) }
                .orEmpty()
            val freqs = cpus.mapNotNull { dir ->
                readKhz(File(dir, "cpufreq/cpuinfo_max_freq"))
                    ?: readKhz(File(dir, "cpufreq/scaling_max_freq"))
            }
            if (freqs.isEmpty()) return emptyList()
            return freqs.groupingBy { it }.eachCount()
                .map { (khz, n) -> CpuCluster(khz, n) }
                .sortedByDescending { it.maxKhz }
        }

        private fun readKhz(file: File): Int? =
            runCatching { file.readText().trim().toInt() }.getOrNull()?.takeIf { it > 0 }
    }
}

/** One cpufreq cluster: its top frequency and how many cores sit at it. */
data class CpuCluster(val maxKhz: Int, val cores: Int) {
    val ghz: Double get() = maxKhz / 1_000_000.0
}

/**
 * One value the profile writes, with the engine's label and a short reason: the card shows what a tap
 * changes before the tap, and Settings shows the same names once it is applied.
 */
data class ProfileSetting(val key: String, val label: String, val value: Any?, val hint: String) {
    /** The value as the card prints it, in the settings' own units. */
    fun valueText(): String = when (value) {
        is Boolean -> if (value) "on" else "off"
        is Int -> value.toString()
        else -> value?.toString().orEmpty()
    }
}

/** "10 cores · 2×3.9 + 4×3.4 + 2×1.9 + 2×1.8 GHz", or "" when sysfs could not be read. */
fun Qwen38Profile.clusterText(): String {
    if (clusters.isEmpty()) return ""
    val parts = clusters.joinToString(" + ") { String.format(Locale.US, "%d×%.1f", it.cores, it.ghz) }
    return "$coreCount cores ($fastCoreCount fast) · $parts GHz"
}

/** "15.3 GB", decimal as the catalog quotes sizes, from MemTotal. */
fun Qwen38Profile.ramText(): String = String.format(Locale.US, "%.1f GB RAM", ramMb / 1000.0)

/** The card's one-line summary of what the profile will do, before its values are listed. */
fun Qwen38Profile.summary(pinned: Boolean, mtp: Boolean = false): String {
    val mtpOn = mtp && mtpHeadPath != null
    return (if (pinned) "Pin the dense weights, " else "Copy the dense weights, ") +
        (if (mtpOn) {
            String.format(Locale.US, "hold the expert cache at %d MB so the head and its draft fit, ", mtpCacheMb)
        } else {
            String.format(Locale.US, "hold the expert cache at %d MB, ", cacheMb)
        }) +
        String.format(Locale.US, "run %d of the routed experts with %d decode / %d prefill threads, and hold a 4K context. ", activeExperts, decodeThreads, prefillThreads) +
        (if (mtpOn) {
            "Drafts one token per decode; measured +5% on prose (83% accepted) and +31% on formulaic text at width 2."
        } else {
            "One token per decode; the head's RAM is free for the expert cache. Four experts measured 3.1 tok/s on Snapdragon 8 Gen 3 / 2.4 on XRING O1; both passed the 150-item gate."
        })
}
