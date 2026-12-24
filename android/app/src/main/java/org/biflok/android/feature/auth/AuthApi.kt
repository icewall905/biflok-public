package org.biflok.android.feature.auth

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.Header
import retrofit2.http.POST

interface AuthApi {
    @POST("login")
    suspend fun login(
        @Body body: LoginRequest,
    ): AuthUserDto

    @GET("session")
    suspend fun session(): AuthUserDto

    @POST("logout")
    suspend fun logout(
        @Header("Cookie") cookie: String? = null,
    ): LogoutResponse
}
