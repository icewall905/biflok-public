package org.biflok.android.feature.pets

import retrofit2.http.Body
import retrofit2.http.GET
import retrofit2.http.POST
import retrofit2.http.Path

/** Pet console routes under `/admin/api/hive` (see server/biflok/hive/api_wave2.py). */
interface PetsApi {
    @GET("hive/pets")
    suspend fun listPets(): PetListDto

    @GET("hive/pets/{id}")
    suspend fun getPet(
        @Path("id") id: String,
    ): PetDto

    @POST("hive/pets/{id}/chat")
    suspend fun chat(
        @Path("id") id: String,
        @Body body: PetChatRequest,
    ): PetChatResponse
}
