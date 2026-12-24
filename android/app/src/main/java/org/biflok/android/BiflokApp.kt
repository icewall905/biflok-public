package org.biflok.android

import android.app.Application
import org.biflok.android.core.AppContainer

class BiflokApp : Application() {
    val container: AppContainer by lazy { AppContainer(this) }
}
