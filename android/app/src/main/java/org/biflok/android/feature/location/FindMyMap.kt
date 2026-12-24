package org.biflok.android.feature.location

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.ColorMatrixColorFilter
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Typeface
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalInspectionMode
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.graphics.createBitmap
import androidx.core.graphics.drawable.toDrawable
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import org.biflok.android.core.ui.theme.LocalBiflokColors
import org.osmdroid.config.Configuration
import org.osmdroid.tileprovider.tilesource.TileSourceFactory
import org.osmdroid.util.BoundingBox
import org.osmdroid.util.GeoPoint
import org.osmdroid.views.CustomZoomButtonsController
import org.osmdroid.views.MapView
import org.osmdroid.views.overlay.Marker
import org.osmdroid.views.overlay.Polygon
import java.io.File
import kotlin.math.cos
import kotlin.math.sin

/** Map colours, resolved from the theme once per composition. */
private data class MapPalette(
    val honey: Int,
    val ink: Int,
    val edge: Int,
    val dark: Boolean,
)

/**
 * Dark tiles for the honey-on-black theme: invert, then turn the hue half way round so water
 * stays blue and parks green (a plain inversion makes them orange and purple), then take a little
 * saturation and light out so the map sits behind the markers.
 */
internal object DarkTiles {
    private const val SATURATION = 0.7f
    private const val BRIGHTNESS = 0.85f

    /** A 4x5 colour matrix in the layout of android.graphics.ColorMatrix (offsets in 0..255). */
    val matrix: FloatArray by lazy {
        val invert =
            floatArrayOf(
                -1f,
                0f,
                0f,
                0f,
                255f,
                0f,
                -1f,
                0f,
                0f,
                255f,
                0f,
                0f,
                -1f,
                0f,
                255f,
                0f,
                0f,
                0f,
                1f,
                0f,
            )
        // Luminance-preserving hue rotation by 180 degrees (cos = -1, sin = 0).
        val lr = 0.213f
        val lg = 0.715f
        val lb = 0.072f
        val hue =
            floatArrayOf(
                2 * lr - 1,
                2 * lg,
                2 * lb,
                0f,
                0f,
                2 * lr,
                2 * lg - 1,
                2 * lb,
                0f,
                0f,
                2 * lr,
                2 * lg,
                2 * lb - 1,
                0f,
                0f,
                0f,
                0f,
                0f,
                1f,
                0f,
            )
        val s = SATURATION
        val saturation =
            floatArrayOf(
                lr * (1 - s) + s,
                lg * (1 - s),
                lb * (1 - s),
                0f,
                0f,
                lr * (1 - s),
                lg * (1 - s) + s,
                lb * (1 - s),
                0f,
                0f,
                lr * (1 - s),
                lg * (1 - s),
                lb * (1 - s) + s,
                0f,
                0f,
                0f,
                0f,
                0f,
                1f,
                0f,
            )
        val b = BRIGHTNESS
        val dim =
            floatArrayOf(
                b,
                0f,
                0f,
                0f,
                0f,
                0f,
                b,
                0f,
                0f,
                0f,
                0f,
                0f,
                b,
                0f,
                0f,
                0f,
                0f,
                0f,
                1f,
                0f,
            )
        listOf(hue, saturation, dim).fold(invert) { acc, next -> concat(next, acc) }
    }

    val filter: ColorMatrixColorFilter by lazy { ColorMatrixColorFilter(matrix) }

    /** [outer] applied after [inner], as ColorMatrix.postConcat does. */
    internal fun concat(
        outer: FloatArray,
        inner: FloatArray,
    ): FloatArray {
        val out = FloatArray(20)
        for (row in 0 until 4) {
            for (col in 0 until 5) {
                var v = if (col == 4) outer[row * 5 + 4] else 0f
                for (k in 0 until 4) v += outer[row * 5 + k] * inner[k * 5 + col]
                out[row * 5 + col] = v
            }
        }
        return out
    }

    /** The matrix applied to one RGB colour, clamped like the renderer does. */
    internal fun apply(rgb: Int): Triple<Int, Int, Int> {
        val c = floatArrayOf(((rgb shr 16) and 0xFF).toFloat(), ((rgb shr 8) and 0xFF).toFloat(), (rgb and 0xFF).toFloat())
        val m = matrix

        fun channel(row: Int) =
            (m[row * 5] * c[0] + m[row * 5 + 1] * c[1] + m[row * 5 + 2] * c[2] + m[row * 5 + 4]).toInt().coerceIn(0, 255)
        return Triple(channel(0), channel(1), channel(2))
    }
}

/** osmdroid identifies the app to the tile servers and caches tiles inside the app's cache dir. */
internal object OsmdroidSetup {
    @Volatile
    private var done = false

    fun ensure(context: Context) {
        if (done) return
        val config = Configuration.getInstance()
        config.userAgentValue = context.packageName
        val base = File(context.cacheDir, "osmdroid")
        config.osmdroidBasePath = base
        config.osmdroidTileCache = File(base, "tiles")
        done = true
    }
}

/**
 * OpenStreetMap with a honey comb-cell marker per person, an accuracy circle around each and
 * the home zone. It fits everyone on first load and centres on a person when [focusVersion]
 * changes. In previews it is a plain placeholder.
 */
@Composable
fun FindMyMap(
    people: List<FoundPersonDto>,
    home: HomeZoneDto?,
    selectedKey: String?,
    focusVersion: Int,
    onSelect: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    if (LocalInspectionMode.current) {
        Box(modifier = modifier.background(MaterialTheme.colorScheme.surfaceVariant).testTag("find_my_map_placeholder"))
        return
    }
    val context = LocalContext.current
    val c = LocalBiflokColors.current
    val palette =
        MapPalette(
            honey = MaterialTheme.colorScheme.primary.toArgb(),
            ink = MaterialTheme.colorScheme.onPrimary.toArgb(),
            edge = c.goldHi.toArgb(),
            dark = c.isDark,
        )
    val density = LocalDensity.current.density
    val currentOnSelect by rememberUpdatedState(onSelect)
    val mapView =
        remember {
            OsmdroidSetup.ensure(context)
            MapView(context).apply {
                setTileSource(TileSourceFactory.MAPNIK)
                setMultiTouchControls(true)
                zoomController.setVisibility(CustomZoomButtonsController.Visibility.NEVER)
                isTilesScaledToDpi = true
                minZoomLevel = 3.0
                maxZoomLevel = 19.0
                controller.setZoom(4.0)
            }
        }
    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner, mapView) {
        val observer =
            LifecycleEventObserver { _, event ->
                when (event) {
                    Lifecycle.Event.ON_RESUME -> mapView.onResume()
                    Lifecycle.Event.ON_PAUSE -> mapView.onPause()
                    else -> Unit
                }
            }
        lifecycleOwner.lifecycle.addObserver(observer)
        if (lifecycleOwner.lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) mapView.onResume()
        onDispose {
            lifecycleOwner.lifecycle.removeObserver(observer)
            mapView.onPause()
            mapView.onDetach()
        }
    }
    var fitted by remember { mutableStateOf(false) }
    Box(modifier = modifier) {
        AndroidView(
            factory = { mapView },
            modifier = Modifier.testTag("find_my_map"),
            update = { map ->
                map.overlayManager.tilesOverlay.setColorFilter(if (palette.dark) DarkTiles.filter else null)
                drawOverlays(map, people, home, selectedKey, palette, density) { key -> currentOnSelect(key) }
            },
        )
        Text(
            text = "© OpenStreetMap contributors",
            style = MaterialTheme.typography.labelSmall,
            color = c.faint,
            modifier =
                Modifier
                    .align(Alignment.BottomEnd)
                    .background(MaterialTheme.colorScheme.surface.copy(alpha = 0.7f))
                    .padding(horizontal = 6.dp, vertical = 2.dp),
        )
    }
    LaunchedEffect(people, home) {
        if (!fitted && (people.isNotEmpty() || home != null)) {
            fitted = true
            whenLaidOut(mapView) { fitAll(mapView, people, home, density) }
        }
    }
    LaunchedEffect(focusVersion) {
        if (focusVersion == 0) return@LaunchedEffect
        val person = people.firstOrNull { it.key == selectedKey } ?: return@LaunchedEffect
        val zoom = maxOf(mapView.zoomLevelDouble, FOCUS_ZOOM)
        mapView.controller.animateTo(GeoPoint(person.lat, person.lon), zoom, FOCUS_ANIMATION_MS)
    }
}

private const val FOCUS_ZOOM = 15.0
private const val SINGLE_POINT_ZOOM = 15.0
private const val FOCUS_ANIMATION_MS = 600L

private fun whenLaidOut(
    map: MapView,
    block: () -> Unit,
) {
    if (map.width > 0 && map.height > 0) {
        block()
    } else {
        map.addOnFirstLayoutListener { _, _, _, _, _ -> block() }
    }
}

private fun fitAll(
    map: MapView,
    people: List<FoundPersonDto>,
    home: HomeZoneDto?,
    density: Float,
) {
    val points = people.map { GeoPoint(it.lat, it.lon) } + listOfNotNull(home?.let { GeoPoint(it.lat, it.lon) })
    if (points.isEmpty()) return
    val box = BoundingBox.fromGeoPointsSafe(points)
    if (points.size == 1 || (box.latitudeSpan < 0.002 && box.longitudeSpanWithDateLine < 0.002)) {
        map.controller.setZoom(SINGLE_POINT_ZOOM)
        map.controller.setCenter(box.centerWithDateLine)
        return
    }
    map.zoomToBoundingBox(box, false, (48 * density).toInt())
}

private fun drawOverlays(
    map: MapView,
    people: List<FoundPersonDto>,
    home: HomeZoneDto?,
    selectedKey: String?,
    palette: MapPalette,
    density: Float,
    onSelect: (String) -> Unit,
) {
    map.overlays.clear()
    home?.let { zone ->
        map.overlays.add(
            circle(GeoPoint(zone.lat, zone.lon), zone.radiusM, palette.edge, fillAlpha = 0x22, strokeWidth = 2f * density).apply {
                title = "Home"
            },
        )
    }
    people.forEach { person ->
        person.accuracyM?.takeIf { it > 0 }?.let { radius ->
            map.overlays.add(circle(GeoPoint(person.lat, person.lon), radius, palette.honey, fillAlpha = 0x26, strokeWidth = 1f * density))
        }
    }
    // The selected person is drawn last, so their marker sits on top.
    people.sortedBy { it.key == selectedKey }.forEach { person ->
        val marker = Marker(map)
        marker.position = GeoPoint(person.lat, person.lon)
        marker.setAnchor(Marker.ANCHOR_CENTER, Marker.ANCHOR_CENTER)
        marker.title = person.name
        marker.icon = hexMarker(initialOf(person.name), person.key == selectedKey, palette, density).toDrawable(map.resources)
        marker.setOnMarkerClickListener { _, _ ->
            onSelect(person.key)
            true
        }
        map.overlays.add(marker)
    }
    map.invalidate()
}

private fun circle(
    center: GeoPoint,
    radiusM: Double,
    color: Int,
    fillAlpha: Int,
    strokeWidth: Float,
): Polygon =
    Polygon().apply {
        points = Polygon.pointsAsCircle(center, radiusM)
        fillPaint.color = (color and 0x00FFFFFF) or (fillAlpha shl 24)
        outlinePaint.color = color
        outlinePaint.strokeWidth = strokeWidth
        setOnClickListener { _, _, _ -> false }
    }

/** A pointy-top comb cell in honey with the person's initial, as the console draws its badges. */
private fun hexMarker(
    initial: String,
    selected: Boolean,
    palette: MapPalette,
    density: Float,
): Bitmap {
    val sizePx = ((if (selected) 48 else 38) * density).toInt()
    val bitmap = createBitmap(sizePx, sizePx)
    val canvas = Canvas(bitmap)
    val r = sizePx / 2f
    val stroke = 2f * density
    val path = Path()
    for (i in 0 until 6) {
        val a = Math.toRadians(-90.0 + 60.0 * i)
        val x = r + (r - stroke) * cos(a).toFloat()
        val y = r + (r - stroke) * sin(a).toFloat()
        if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
    }
    path.close()
    canvas.drawPath(path, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = palette.honey })
    canvas.drawPath(
        path,
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE
            strokeWidth = stroke
            color = if (selected) palette.edge else palette.ink
        },
    )
    val text =
        Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = palette.ink
            textAlign = Paint.Align.CENTER
            textSize = sizePx * 0.42f
            typeface = Typeface.DEFAULT_BOLD
        }
    canvas.drawText(initial, r, r - (text.descent() + text.ascent()) / 2f, text)
    return bitmap
}
