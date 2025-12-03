import httpx
import os
import consul
import random
from ariadne import QueryType, MutationType, make_executable_schema, load_schema_from_path
from dotenv import load_dotenv

load_dotenv()

# ============================================
# CONSUL SERVICE DISCOVERY CONFIGURATION
# ============================================
try:
    consul_client = consul.Consul(
        host=os.getenv('CONSUL_HOST', 'consul'),
        port=int(os.getenv('CONSUL_PORT', 8500))
    )
    print("✅ Consul client initialized successfully")
except Exception as e:
    print(f"❌ Error initializing Consul client: {e}")
    consul_client = None

# Fallback URLs (used if Consul is unavailable)
USERS_SERVICE_URL_DEFAULT = os.getenv("USERS_SERVICE_URL", "http://bookworm_users:8001")
REVIEWS_SERVICE_URL_DEFAULT = os.getenv("REVIEWS_SERVICE_URL", "http://bookworm_reviews:8000")
RECOMMENDATIONS_SERVICE_URL_DEFAULT = os.getenv("RECOMMENDATIONS_SERVICE_URL", "http://bookworm_recommendations:8002")
SCRAPING_SERVICE_URL_DEFAULT = os.getenv("SCRAPING_SERVICE_URL", "http://bookworm_scraping:8080")

# ============================================
# SERVICE DISCOVERY HELPER FUNCTIONS
# ============================================

def get_service_url(service_name: str, default_url: str) -> str:
    """
    Obtiene dinámicamente la URL de un servicio desde Consul.
    Implementa Hot Spare con balanceo de carga round-robin aleatorio.
    
    Args:
        service_name: Nombre del servicio en Consul (ej: 'back-scraping')
        default_url: URL de fallback si Consul falla
        
    Returns:
        URL del servicio seleccionado (ej: 'http://bookworm_scraping_1:8080')
    """
    if consul_client is None:
        print(f"⚠️ Consul not available, using default URL for {service_name}")
        return default_url
    
    try:
        # Consultar Consul por instancias saludables
        index, services = consul_client.health.service(
            service_name,
            passing=True  # Solo instancias con health check "passing"
        )
        
        if not services:
            print(f"⚠️ No healthy instances found for {service_name}, using default")
            return default_url
        
        # Hot Spare: Selección aleatoria entre todas las instancias healthy
        # Esto distribuye el tráfico uniformemente
        selected_service = random.choice(services)
        
        address = selected_service['Service']['Address']
        port = selected_service['Service']['Port']
        service_url = f"http://{address}:{port}"
        
        print(f"✅ Selected {service_name} instance: {service_url}")
        return service_url
        
    except Exception as e:
        print(f"❌ Error querying Consul for {service_name}: {e}")
        return default_url

def get_scraping_service_url() -> str:
    """Obtiene URL dinámica del servicio de scraping con Hot Spare."""
    return get_service_url('back-scraping', SCRAPING_SERVICE_URL_DEFAULT)

def get_users_service_url() -> str:
    """Obtiene URL dinámica del servicio de usuarios."""
    return get_service_url('back-users', USERS_SERVICE_URL_DEFAULT)

def get_reviews_service_url() -> str:
    """Obtiene URL dinámica del servicio de reviews."""
    return get_service_url('back-reviews', REVIEWS_SERVICE_URL_DEFAULT)

def get_recommendations_service_url() -> str:
    """Obtiene URL dinámica del servicio de recomendaciones."""
    return get_service_url('back-recommendations', RECOMMENDATIONS_SERVICE_URL_DEFAULT)

# ============================================
# GRAPHQL SCHEMA AND TYPES
# ============================================

type_defs = load_schema_from_path("gateway/schema.graphql")

query = QueryType()
mutation = MutationType()

async def make_request(method: str, url: str, info=None, **kwargs):
    """Función helper para hacer peticiones a los microservicios."""
    headers = {}
    if info and "request" in info.context:
        auth_header = info.context["request"].headers.get("authorization")
        if auth_header:
            headers["Authorization"] = auth_header

    async with httpx.AsyncClient(timeout=30.0) as client:
        try:
            response = await client.request(method, url, headers=headers, **kwargs)
            response.raise_for_status()
            return response.json()
        except httpx.ReadTimeout:
            raise Exception(f"Timeout al conectar con {url}")
        except httpx.HTTPStatusError as e:
            raise Exception(f"Error HTTP {e.response.status_code}: {e.response.text}")
        except Exception as e:
            raise Exception(f"Error en la petición: {str(e)}")

def normalize_review(review):
    """Normaliza una review de MongoDB para GraphQL"""
    if review and "_id" in review:
        review["id"] = review["_id"]
    return review

def normalize_reviews(reviews):
    """Normaliza una lista de reviews"""
    if reviews:
        return [normalize_review(review) for review in reviews]
    return reviews

# ============================================
# QUERIES - SERVICIO DE RESEÑAS
# ============================================

@query.field("searchBooks")
async def resolve_search_books(_, info, query):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/books/search?q={query}"
    return await make_request("GET", url)

@query.field("book")
async def resolve_book(_, info, id):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/books/id/{id}"
    return await make_request("GET", url)

@query.field("reviewsForBook")
async def resolve_reviews_for_book(_, info, bookId):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/reviews/book/{bookId}"
    reviews = await make_request("GET", url)
    return normalize_reviews(reviews)

@query.field("myReviews")
async def resolve_my_reviews(_, info):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/reviews/my-reviews"
    reviews = await make_request("GET", url, info)
    return normalize_reviews(reviews)

# ============================================
# QUERIES - SERVICIO DE USUARIOS
# ============================================

@query.field("me")
async def resolve_me(_, info):
    users_url = get_users_service_url()
    url = f"{users_url}/api/accounts/profile/"
    return await make_request("GET", url, info)

@query.field("userProfile")
async def resolve_user_profile(_, info, userId):
    """Obtiene el perfil público de un usuario específico"""
    users_url = get_users_service_url()
    url = f"{users_url}/api/accounts/users/{userId}/profile/"
    return await make_request("GET", url, info)

# ============================================
# QUERIES - SERVICIO DE RECOMENDACIONES
# ============================================

@query.field("recommendations")
async def resolve_recommendations(_, info, level=None):
    """
    Obtiene recomendaciones generales del usuario.
    level: Nivel de recomendación (1, 2, o 3). Si no se especifica, devuelve todos los niveles.
    """
    recs_url = get_recommendations_service_url()
    url = f"{recs_url}/api/v1/user/recommendations"
    if level:
        url += f"?level={level}"
    return await make_request("GET", url, info)

@query.field("collaborativeRecommendations")
async def resolve_collaborative_recommendations(_, info):
    """
    Obtiene recomendaciones basadas en filtrado colaborativo (Nivel 3).
    """
    recs_url = get_recommendations_service_url()
    url = f"{recs_url}/api/v1/user/recommendations/collaborative"
    
    try:
        result = await make_request("GET", url, info)
        
        # Si el resultado no es una lista, devolver lista vacía
        if not isinstance(result, list):
            # Puede venir en formato {"recommendations": [...]}
            if isinstance(result, dict) and "recommendations" in result:
                return result["recommendations"]
            return []
        
        return result
    except Exception as e:
        # En caso de error, devolver lista vacía en lugar de error
        print(f"Warning: Error getting collaborative recommendations: {e}")
        return []

@query.field("myRatings")
async def resolve_my_ratings(_, info):
    """Obtiene todas las calificaciones del usuario actual"""
    recs_url = get_recommendations_service_url()
    url = f"{recs_url}/api/v1/user/ratings"
    return await make_request("GET", url, info)

# ============================================
# MUTATIONS - SERVICIO DE USUARIOS
# ============================================

@mutation.field("login")
async def resolve_login(_, info, email, password):
    users_url = get_users_service_url()
    url = f"{users_url}/api/accounts/login/"
    payload = {"email": email, "password": password}
    return await make_request("POST", url, json=payload)

@mutation.field("register")
async def resolve_register(_, info, email, password, firstName, lastName, description=None):
    users_url = get_users_service_url()
    url = f"{users_url}/api/accounts/register/"
    payload = {
        "email": email,
        "password": password,
        "first_name": firstName,
        "last_name": lastName,
        "description": description or ""
    }
    return await make_request("POST", url, json=payload)

@mutation.field("updateProfile")
async def resolve_update_profile(_, info, firstName=None, lastName=None, avatar=None, bio=None):
    """Actualiza el perfil del usuario actual"""
    users_url = get_users_service_url()
    url = f"{users_url}/api/accounts/profile/update/"
    
    payload = {}
    if firstName is not None:
        payload["first_name"] = firstName
    if lastName is not None:
        payload["last_name"] = lastName
    if avatar is not None:
        payload["avatar"] = avatar
    if bio is not None:
        payload["bio"] = bio
    
    if not payload:
        raise Exception("Debes proporcionar al menos un campo para actualizar")
    
    return await make_request("PUT", url, info, json=payload)

# ============================================
# MUTATIONS - SERVICIO DE RESEÑAS
# ============================================

@mutation.field("createReview")
async def resolve_create_review(_, info, googleBookId, content, rating):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/reviews/"
    payload = {
        "google_book_id": googleBookId,
        "content": content,
        "rating": rating,
    }
    result = await make_request("POST", url, info, json=payload)
    return normalize_review(result)

@mutation.field("updateReview")
async def resolve_update_review(_, info, id, content=None, rating=None):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/reviews/{id}"
    
    payload = {}
    if content is not None:
        payload["content"] = content
    if rating is not None:
        payload["rating"] = rating
    
    if not payload:
        raise Exception("Debes proporcionar al menos content o rating")
    
    result = await make_request("PATCH", url, info, json=payload)
    return normalize_review(result)

@mutation.field("deleteReview")
async def resolve_delete_review(_, info, id):
    reviews_url = get_reviews_service_url()
    url = f"{reviews_url}/reviews/{id}"
    return await make_request("DELETE", url, info)

# ============================================
# MUTATIONS - SERVICIO DE RECOMENDACIONES
# ============================================

@mutation.field("saveGenres")
async def resolve_save_genres(_, info, genres):
    """
    Guarda los géneros preferidos del usuario en ambos servicios:
    1. Servicio de usuarios (para el perfil)
    2. Servicio de recomendaciones (para el algoritmo)
    """
    # Primero guardar en el servicio de usuarios
    users_url = get_users_service_url()
    url_users = f"{users_url}/api/accounts/profile/genres/"
    await make_request("POST", url_users, info, json={"preferred_genres": genres})
    
    # Luego guardar en el servicio de recomendaciones
    recs_url = get_recommendations_service_url()
    url_recs = f"{recs_url}/api/v1/user/genres"
    result = await make_request("POST", url_recs, info, json={"genres": genres})
    
    return result

@mutation.field("searchBook")
async def resolve_search_book(_, info, bookId, title, authors=None, categories=None, publishedDate=None, description=None):
    """
    Registra que el usuario ha buscado/visto un libro específico.
    Esto se usa para el nivel 2 de recomendaciones (basadas en búsquedas).
    """
    recs_url = get_recommendations_service_url()
    url = f"{recs_url}/api/v1/user/search_book"
    
    payload = {
        "bookId": bookId,
        "title": title,
        "authors": authors or [],
        "categories": categories or [],
        "publishedDate": publishedDate or "",
        "description": description or ""
    }
    
    return await make_request("POST", url, info, json=payload)

@mutation.field("rateBook")
async def resolve_rate_book(_, info, bookId, stars):
    """
    Permite al usuario calificar un libro con estrellas (1-5).
    Esta calificación se usa para el nivel 3 de recomendaciones (filtrado colaborativo).
    """
    recs_url = get_recommendations_service_url()
    url = f"{recs_url}/api/v1/user/rate_book"
    
    payload = {
        "bookId": bookId,
        "stars": stars
    }
    
    try:
        result = await make_request("POST", url, info, json=payload)
        # Asegurar que los campos opcionales existan
        return {
            "user_id": result.get("user_id"),
            "bookId": result.get("bookId"),
            "title": result.get("title") or f"Book {bookId}",
            "authors": result.get("authors") or [],
            "stars": result.get("stars"),
            "timestamp": result.get("timestamp"),
            "message": result.get("message", "Rating saved successfully")
        }
    except Exception as e:
        # Si falla, devolver información básica
        raise Exception(f"Error al calificar el libro: {str(e)}")

@mutation.field("confirmPreferences")
async def resolve_confirm_preferences(_, info):
    """
    Confirma que el usuario ya seleccionó sus gustos iniciales.
    Se llama después de que el usuario escoge sus géneros favoritos.
    """
    users_url = get_users_service_url()
    url = f"{users_url}/api/accounts/confirm-preferences/"
    return await make_request("POST", url, info)

# ============================================
# QUERIES - SERVICIO DE WEB SCRAPING
# ============================================

@query.field("getBookPrices")
async def resolve_get_book_prices(_, info, bookTitle):
    """
    Obtiene los precios de un libro haciendo scraping en tiempo real.
    Si el scraping no encuentra resultados, busca en la base de datos histórica.
    Usa Hot Spare con balanceo de carga automático.
    """
    # URL encode del título del libro
    from urllib.parse import quote
    encoded_title = quote(bookTitle)
    
    # Obtener URL dinámica del servicio de scraping (Hot Spare)
    scraping_url = get_scraping_service_url()
    scrape_url = f"{scraping_url}/scrape/{encoded_title}"
    
    try:
        scrape_result = await make_request("GET", scrape_url, info)
        
        # Si el scraping encontró precios, devolverlos
        if scrape_result.get("prices") and len(scrape_result.get("prices", [])) > 0:
            return {
                "book_title": scrape_result.get("book_title", bookTitle),
                "prices": scrape_result.get("prices", []),
                "status": scrape_result.get("status", "success"), 
                "message": scrape_result.get("message", "Precios encontrados en tiempo real")
            }
        
        # Si no encontró precios, buscar en la base de datos histórica
        print(f"🔄 Scraping no encontró precios para '{bookTitle}', buscando en BD histórica...")
        # Obtener URL dinámica nuevamente para el endpoint de libros
        scraping_url_books = get_scraping_service_url()
        books_url = f"{scraping_url_books}/books"
        books_result = await make_request("GET", books_url, info)
        
        # Filtrar libros que coincidan con el título buscado
        historical_prices = []
        if books_result.get("books"):
            for book in books_result.get("books", []):
                book_title_clean = book.get("title", "").lower().strip()
                search_title_clean = bookTitle.lower().strip()
                
                # Buscar coincidencias parciales o exactas
                if (search_title_clean in book_title_clean or 
                    book_title_clean in search_title_clean or
                    any(word in book_title_clean for word in search_title_clean.split() if len(word) > 3)):
                    
                    historical_prices.append({
                        "id": book.get("id"),
                        "title": book.get("title"),
                        "price": book.get("price"),
                        "source": book.get("source"),
                        "scraped_at": book.get("scraped_at")
                    })
        
        if historical_prices:
            return {
                "book_title": bookTitle,
                "prices": historical_prices,
                "status": "success",
                "message": f"Precios encontrados en base de datos histórica ({len(historical_prices)} resultados)"
            }
        
        # Si tampoco encontró en la BD histórica
        return {
            "book_title": bookTitle,
            "prices": [],
            "status": "error",
            "message": "No se encontraron precios ni en tiempo real ni en datos históricos"
        }
        
    except Exception as e:
        print(f"❌ Error en resolve_get_book_prices: {e}")
        return {
            "book_title": bookTitle,
            "prices": [],
            "status": "error",
            "message": f"Error obteniendo precios: {str(e)}"
        }

@query.field("getAllScrapedBooks")
async def resolve_get_all_scraped_books(_, info):
    """
    Obtiene todos los libros con precios que han sido scrapeados anteriormente.
    Útil para mostrar históricos de precios.
    """
    url = f"{SCRAPING_SERVICE_URL}/books"
    
    try:
        result = await make_request("GET", url, info)
        return {
            "books": result.get("books", []),
            "count": result.get("count", 0),
            "timestamp": result.get("timestamp", "")
        }
    except Exception as e:
        return {
            "books": [],
            "count": 0, 
            "timestamp": "",
            "message": f"Error obteniendo libros scrapeados: {str(e)}"
        }

# ============================================
# CREACIÓN DEL SCHEMA
# ============================================

schema = make_executable_schema(type_defs, query, mutation)