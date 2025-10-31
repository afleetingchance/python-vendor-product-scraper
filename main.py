import asyncio
import aiocfscrape
import json
import re
from crawler import CatalogCrawler, RawCrawledProduct, RawCrawledProductImage, _build_browser_headers
from pydantic import BaseModel
from bs4 import BeautifulSoup

# Using Pyppeteer as example
# from pyppeteer import launch

# Using Pyppeteer as example
# class PyppeteerCookie(BaseModel):
#     name: str
#     value: str
#     domain: str
#     path: str

class ProductURL(BaseModel):
    pid: str
    url: str

class SkinceuticalCrawler(CatalogCrawler):
    def __init__(self, _scraper) -> None:
        super().__init__()
        self._scraper = _scraper
                                            # Using Pyppeteer as example
    async def _bypass_cloudflare(self, url):# -> list[PyppeteerCookie]:
        try:
            async with self._scraper.get(url) as response:
                pass
                # Using Pyppeteer as example
#                 cookies = self._scraper.cookie_jar
#
#                 formatted_cookies = []
#                 for cookie_domain, cookie_objs in cookies._cookies.items():
#                     for cookie_name, cookie_obj in cookie_objs.items():
#                         formatted_cookies.append(PyppeteerCookie(
#                             name=cookie_obj.key,
#                             value=cookie_obj.value,
#                             domain=cookie_obj['domain'],
#                             path=cookie_obj['path'],
#                         ))
#                 return formatted_cookies
        except Exception as e:
            print(f"Error with bypassing Cloudflare: {e}")

    async def _get_category_urls(self, base_url: str) -> list[str]:
        urls = []

        try:
            async with self._scraper.get(base_url) as response:
                html = await response.text()
                soup = BeautifulSoup(html, 'html.parser')
                product_elements = soup.select('div.c-carousel__item > div > a.c-link')
                urls = [f"https://www.skinceuticals.com{element.get('href')}?start=0&sz=10000" for element in product_elements]
        except Exception as e:
            print(f"Error while parsing category page {category_url}: {e}")
        finally:
            return urls

# Using Pyppeteer as example
#     async def _get_category_urls(
#         self,
#         base_url: str,
#         headers: dict | None = None,
#         cookies: list[PyppeteerCookie] | None = None
#     ) -> list[str]:
#         try:
#             urls = []
#
#             browser = await launch(headless=True)
#             page = await browser.newPage()
#
#             if cookies:
#                 dumped_cookies = [cookie.model_dump() for cookie in cookies]
#                 await page.setCookie(*dumped_cookies)
#
#             await page.setUserAgent(headers['User-Agent'])
#             await page.cookies()
#
#             await page.goto(base_url)
#             await page.waitForSelector('.c-link', {'timeout': 10000})
#             content = await page.content()
#             links = await page.querySelectorAll('div.c-carousel__item > div > a.c-link')
#
#             for link in links:
#                 href = await page.evaluate('(el) => el.href', link)
#                 urls.append(f"{href}?start=0&sz=10000")
#
#             return urls
#         except Exception as e:
#             print(f"Error while parsing store page: {e}")
#             return []
#         finally:
#             await browser.close()

    async def _get_product_urls_from_category_page(
        self,
        category_url: str
    )-> list[str]:
        product_urls = {}
        print(f"Fetching category page: {category_url} ...")

        try:
            async with self._scraper.get(category_url) as response:
                html = await response.text()
                soup = BeautifulSoup(html, 'html.parser')
                product_elements = soup.select('div.c-product-tile__wrapper[data-analytics]')
                analytics = [product_element.get('data-analytics', '{}') for product_element in product_elements]

                for analytic in analytics:
                    analytic_dict = json.loads(analytic)
                    products = analytic_dict.get('products', {})
                    for product in products:
                        product_urls[product.get('pid', '')] = product.get('url', '')

                return product_urls.values()
        except Exception as e:
            print(f"Error while parsing category page {category_url}: {e}")


    async def get_sitemap_urls(self) -> list[str]:
        pass

    async def get_product_from_url(
        self,
        url: str
    ) -> list[RawCrawledProduct] | None:
        print(f"Fetching product page: {url} ...")

        try:
            response = await self._scraper.get(url)
            html = await response.text()
            soup = BeautifulSoup(html, 'html.parser')
            script_elements = soup.select("script[type='application/ld+json']")

            products_data = None
            for script in script_elements:
                try:
                    content = script.string
                    json_data = json.loads(content)
                    if isinstance(json_data, dict) and (json_data.get('@type') == 'Product' or json_data.get('@type') == 'ProductGroup'):
                        products_data = json_data
                        break
                except json.JSONDecodeError as e:
                    continue

            if isinstance(products_data, dict):
                products = []

                name = products_data.get('name', '')
                description = products_data.get('description', '')

                for variant in products_data.get('hasVariant', {}):
                    image = variant.get('image', '')
                    price = variant.get('offers', {}).get('price')

                    url = variant.get('offers', {}).get('url', '')
                    sku_match = re.search(r"([^\/\s]+)\.html$", url)
                    sku = sku_match.group(1) if sku_match else ''

                    category_match = re.search(r"/skincare/([^\/\s]+)/", url)
                    category = category_match.group(1) if category_match else ''

                    image_alt_match = re.search(r"/([^\/]+)\.\w+$", image)
                    image_alt = image_alt_match.group(1) if image_alt_match else ''

                    products.append(RawCrawledProduct(
                        supplier_sku=sku,
                        manufacturer_sku=sku,
                        name=name,
                        url=url,
                        current_price=price,
                        category=[category],
                        description=description,
                        meta_description = description,
                        images=[RawCrawledProductImage(data=image, alt=image_alt)]
                    ))

            return products or None
        except Exception as e:
            print(f"Error while parsing product page {url}: {e}")

async def main():
    store_page_url = "https://www.skinceuticals.com/skincare"
    headers = _build_browser_headers()
    _scraper = aiocfscrape.CloudflareScraper()

    async with _scraper:
        try:
            skinceuticals = SkinceuticalCrawler(_scraper)
            skinceuticals._scraper.headers.update(headers)
            await skinceuticals._bypass_cloudflare(store_page_url)
            category_urls = await skinceuticals._get_category_urls(store_page_url)

            # Reduce category URLs for testing
#             category_urls = category_urls[:2]

            product_urls = []
            for category_url in category_urls:
                url_batch = await skinceuticals._get_product_urls_from_category_page(category_url)
                if url_batch:
                    product_urls += url_batch

            # Reduce product URLs for testing
#             product_urls = product_urls[:2]

            raw_products = []
            for product_url in product_urls:
                product_batch = await skinceuticals.get_product_from_url(product_url)
                if product_batch:
                    raw_products += product_batch

            print("Raw Products:")
            for product in raw_products:
                print(json.dumps(product.model_dump(), indent=4))
        except Exception as e:
            print(f"Error in main(): {e}")


if __name__ == "__main__":
    asyncio.run(main())
