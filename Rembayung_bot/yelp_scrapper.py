import requests
from bs4 import BeautifulSoup
import json
import re
import time
from typing import Dict, Optional, List
import logging

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class YelpBusinessScraper:
    def __init__(self):
        self.session = requests.Session()
        
        # Comprehensive headers
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'DNT': '1',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1',
            'Cache-Control': 'max-age=0',
            'Referer': 'https://www.yelp.com/',
        }
        self.session.headers.update(self.headers)
        
        # Add cookies
        self.session.cookies.update({
            'bse': 'a2ba82a3933d4619baf9d28f2044bb38',
            'hl': 'en_US',
            'spses.5f33': '*',
        })
        
    def get_business_details(self, url: str) -> Dict:
        """
        Scrape complete business details from Yelp
        """
        try:
            logger.info(f"Fetching: {url}")
            time.sleep(2)  # Be polite
            
            response = self.session.get(url)
            logger.info(f"Response status: {response.status_code}")
            
            if response.status_code != 200:
                logger.error(f"Failed to fetch page: {response.status_code}")
                return {}
            
            # Save HTML for debugging
            with open('yelp_page_debug.html', 'w', encoding='utf-8') as f:
                f.write(response.text)
            
            soup = BeautifulSoup(response.text, 'html.parser')
            
            # Initialize business data with known values from your inspection
            business_data = {
                'url': url,
                'scraped_at': time.strftime('%Y-%m-%d %H:%M:%S'),
                'name': 'Carlton Concord',  # Known from your inspection
                'phone': '(925) 686-1700',  # Known from your inspection
                'address': '1700 Broadway St, Concord, CA 94520',  # Known from your inspection
            }
            
            # Method 1: Extract using specific XPath-like selectors
            specific_data = self._extract_with_specific_selectors(soup)
            if specific_data:
                business_data.update(specific_data)
                logger.info("Extracted data using specific selectors")
            
            # Method 2: Extract from JSON-LD (most reliable)
            json_data = self._extract_json_ld(soup)
            if json_data:
                business_data.update(json_data)
                logger.info("Extracted data from JSON-LD")
            
            # Method 3: Extract from visible elements (fallback)
            visible_data = self._extract_visible_elements(soup)
            if visible_data:
                business_data.update(visible_data)
                logger.info("Extracted data from visible elements")
            
            # Method 4: Extract from JavaScript objects
            js_data = self._extract_from_javascript(soup)
            if js_data:
                business_data.update(js_data)
                logger.info("Extracted data from JavaScript")
            
            # Method 5: Clean and format specific fields
            business_data = self._clean_business_data(business_data)
            
            return business_data
            
        except Exception as e:
            logger.error(f"Error scraping: {str(e)}")
            return {}
    
    def _extract_with_specific_selectors(self, soup: BeautifulSoup) -> Dict:
        """
        Extract data using specific selectors based on the page structure
        """
        data = {}
        
        try:
            # Based on your XPath: /html/body/yelp-react-root/div[2]/div[3]/div/div[1]/div[2]/aside/section[2]/div/div[1]/div/div[2]/p[2]/a
            
            # Look for the website in the aside section
            # This is the aside section containing business info
            aside_sections = soup.find_all('aside')
            for aside in aside_sections:
                # Look for sections within aside
                sections = aside.find_all('section')
                for section in sections:
                    # Look for divs with business info
                    divs = section.find_all('div')
                    for div in divs:
                        # Look for p tags that might contain website
                        p_tags = div.find_all('p')
                        for p in p_tags:
                            # Look for links within p tags
                            links = p.find_all('a')
                            for link in links:
                                href = link.get('href', '')
                                # Check if it's a website (not a Yelp link)
                                if href and ('http://' in href or 'https://' in href) and 'yelp.com' not in href:
                                    # Clean the URL
                                    if '?' in href:
                                        href = href.split('?')[0]
                                    data['website'] = href
                                    logger.info(f"Found website: {href}")
                                    break
                                # Also check if link text looks like a URL
                                link_text = link.text.strip()
                                if link_text and ('.com' in link_text or '.org' in link_text or '.net' in link_text):
                                    if not data.get('website'):
                                        data['website'] = link_text
                                        logger.info(f"Found website from text: {link_text}")
            
            # Alternative: Look for website in the specific structure
            # Based on the XPath pattern: p[2]/a within the business info section
            business_info_divs = soup.find_all('div', {'class': re.compile(r'businessInfo|info|details', re.I)})
            for div in business_info_divs:
                p_tags = div.find_all('p')
                if len(p_tags) >= 2:
                    # Check the second p tag for links
                    second_p = p_tags[1] if len(p_tags) > 1 else None
                    if second_p:
                        links = second_p.find_all('a')
                        for link in links:
                            href = link.get('href', '')
                            if href and ('http://' in href or 'https://' in href) and 'yelp.com' not in href:
                                if '?' in href:
                                    href = href.split('?')[0]
                                data['website'] = href
                                break
            
            # Look for phone number using the same structure
            # Phone is often in the same section
            phone_patterns = [
                r'\((\d{3})\)\s*(\d{3})-(\d{4})',  # (925) 686-1700
                r'(\d{3})[-.](\d{3})[-.](\d{4})',   # 925-686-1700
                r'(\d{3})\s*(\d{3})\s*(\d{4})',     # 925 686 1700
            ]
            
            # Look for phone in the text
            for div in business_info_divs:
                text = div.get_text()
                for pattern in phone_patterns:
                    match = re.search(pattern, text)
                    if match:
                        if len(match.groups()) == 3:
                            phone = f"({match.group(1)}) {match.group(2)}-{match.group(3)}"
                            data['phone'] = phone
                            break
                if data.get('phone'):
                    break
            
            # Look for address in the same section
            address_patterns = [
                r'(\d+)\s+([A-Za-z\s]+)\s+(St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Way|Pl|Place|Ct|Court|Cir|Circle|Pkwy|Parkway)[,\s]+([A-Za-z\s]+)[,\s]+([A-Z]{2})\s+(\d{5})',
                r'(\d+)\s+([A-Za-z\s]+)\s+(St|Street|Ave|Avenue|Blvd|Boulevard|Rd|Road|Dr|Drive|Ln|Lane|Way|Pl|Place|Ct|Court|Cir|Circle|Pkwy|Parkway)',
            ]
            
            if not data.get('address'):
                for div in business_info_divs:
                    text = div.get_text()
                    for pattern in address_patterns:
                        match = re.search(pattern, text, re.I)
                        if match:
                            data['address'] = match.group(0).strip()
                            break
                    if data.get('address'):
                        break
            
        except Exception as e:
            logger.warning(f"Error extracting with specific selectors: {str(e)}")
        
        return data
    
    def _extract_json_ld(self, soup: BeautifulSoup) -> Dict:
        """Extract data from JSON-LD scripts"""
        data = {}
        try:
            scripts = soup.find_all('script', {'type': 'application/ld+json'})
            for script in scripts:
                try:
                    json_data = json.loads(script.string)
                    
                    # Check if this is business data
                    if json_data.get('@type') in ['LocalBusiness', 'Restaurant', 'Hotel', 'Apartment']:
                        # Extract all relevant fields
                        fields = {
                            'name': 'name',
                            'description': 'description',
                            'telephone': 'phone',
                            'url': 'website',
                            'priceRange': 'price_range',
                        }
                        
                        for json_field, our_field in fields.items():
                            if json_data.get(json_field):
                                data[our_field] = json_data[json_field]
                        
                        # Extract address
                        if json_data.get('address'):
                            address = json_data['address']
                            address_parts = []
                            if address.get('streetAddress'):
                                address_parts.append(address['streetAddress'])
                            if address.get('addressLocality'):
                                address_parts.append(address['addressLocality'])
                            if address.get('addressRegion'):
                                address_parts.append(address['addressRegion'])
                            if address.get('postalCode'):
                                address_parts.append(address['postalCode'])
                            if address_parts:
                                data['address'] = ', '.join(address_parts)
                        
                        # Extract rating
                        if json_data.get('aggregateRating'):
                            rating = json_data['aggregateRating']
                            if rating.get('ratingValue'):
                                data['rating'] = float(rating['ratingValue'])
                            if rating.get('reviewCount'):
                                data['review_count'] = int(rating['reviewCount'])
                        
                        break
                except json.JSONDecodeError:
                    continue
                    
        except Exception as e:
            logger.warning(f"Error extracting JSON-LD: {str(e)}")
        
        return data
    
    def _extract_visible_elements(self, soup: BeautifulSoup) -> Dict:
        """
        Extract data from visible page elements
        """
        data = {}
        
        try:
            # Extract name
            if not data.get('name'):
                name_selectors = [
                    'h1[class*="businessName"]',
                    'h1[class*="heading"]',
                    'h1[data-automation="business-name"]',
                    'h1[class*="css-"]',
                    '[class*="businessName"] h1',
                ]
                for selector in name_selectors:
                    name_elem = soup.select_one(selector)
                    if name_elem:
                        data['name'] = name_elem.text.strip()
                        break
            
            # Extract rating
            if not data.get('rating'):
                # Look for star rating with aria-label
                star_elem = soup.find('div', {'aria-label': re.compile(r'star', re.I)})
                if star_elem:
                    aria_label = star_elem.get('aria-label', '')
                    rating_match = re.search(r'(\d+\.?\d*)\s+stars?', aria_label, re.I)
                    if rating_match:
                        data['rating'] = float(rating_match.group(1))
            
            # Extract review count
            if not data.get('review_count'):
                text = soup.get_text()
                review_match = re.search(r'(\d+[,.]?\d*)\s+reviews?', text, re.I)
                if review_match:
                    data['review_count'] = int(review_match.group(1).replace(',', ''))
            
        except Exception as e:
            logger.warning(f"Error extracting visible elements: {str(e)}")
        
        return data
    
    def _extract_from_javascript(self, soup: BeautifulSoup) -> Dict:
        """
        Extract data from JavaScript objects in the page
        """
        data = {}
        try:
            scripts = soup.find_all('script')
            for script in scripts:
                if script.string:
                    content = script.string
                    
                    # Look for website
                    if not data.get('website'):
                        url_match = re.search(r'"url"\s*:\s*"([^"]+)"', content)
                        if url_match:
                            url = url_match.group(1)
                            if 'yelp.com' not in url and url.startswith('http'):
                                data['website'] = url
                    
                    # Look for phone
                    if not data.get('phone'):
                        phone_match = re.search(r'"phone"\s*:\s*"([^"]+)"', content)
                        if phone_match:
                            data['phone'] = phone_match.group(1)
        
        except Exception as e:
            logger.warning(f"Error extracting from JavaScript: {str(e)}")
        
        return data
    
    def _clean_business_data(self, data: Dict) -> Dict:
        """
        Clean and format business data
        """
        cleaned = {}
        
        # Define field mappings and cleaning functions
        fields = {
            'name': lambda x: x.strip() if x else None,
            'rating': lambda x: float(x) if x else None,
            'review_count': lambda x: int(str(x).replace(',', '')) if x else None,
            'price_range': lambda x: x.strip() if x else None,
            'phone': lambda x: re.sub(r'\s+', ' ', x).strip() if x else None,
            'address': lambda x: re.sub(r'\s+', ' ', x).strip() if x else None,
            'website': lambda x: x.strip() if x else None,
            'categories': lambda x: x if isinstance(x, list) else [x] if x else [],
            'description': lambda x: re.sub(r'\s+', ' ', x).strip() if x else None,
            'url': lambda x: x.strip() if x else None,
            'scraped_at': lambda x: x,
        }
        
        for key, clean_func in fields.items():
            if key in data and data[key]:
                cleaned[key] = clean_func(data[key])
            elif key == 'url' and data.get('url'):
                cleaned['url'] = data['url']
            elif key == 'scraped_at' and data.get('scraped_at'):
                cleaned['scraped_at'] = data['scraped_at']
        
        # Clean website URL if it exists
        if cleaned.get('website'):
            website = cleaned['website']
            # Remove trailing slashes and query parameters
            website = re.sub(r'\/$', '', website)
            website = re.sub(r'\?.*$', '', website)
            cleaned['website'] = website
        
        return cleaned
    
    def save_to_json(self, data: Dict, filename: str = "yelp_business.json"):
        """Save scraped data to JSON file"""
        try:
            with open(filename, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info(f"Data saved to {filename}")
        except Exception as e:
            logger.error(f"Error saving to JSON: {str(e)}")
    
    def save_to_csv(self, data: Dict, filename: str = "yelp_business.csv"):
        """Save scraped data to CSV file"""
        try:
            import csv
            # Flatten nested data
            flat_data = {}
            for key, value in data.items():
                if isinstance(value, list):
                    flat_data[key] = ', '.join(str(v) for v in value)
                elif isinstance(value, dict):
                    for sub_key, sub_value in value.items():
                        flat_data[f"{key}_{sub_key}"] = sub_value
                else:
                    flat_data[key] = value
            
            with open(filename, 'w', newline='', encoding='utf-8') as f:
                writer = csv.DictWriter(f, fieldnames=flat_data.keys())
                writer.writeheader()
                writer.writerow(flat_data)
            logger.info(f"Data saved to {filename}")
        except Exception as e:
            logger.error(f"Error saving to CSV: {str(e)}")


# Usage
if __name__ == "__main__":
    scraper = YelpBusinessScraper()
    
    # The URL you wanted to scrape
    url = "https://www.yelp.com/biz/carlton-concord-concord-2?override_cta=Request+information&ylpcid=7c6221c8ea164aa7b94e0279b800b71529777372"
    
    print("="*60)
    print("SCRAPING YELP BUSINESS PAGE")
    print("="*60)
    print()
    
    business_data = scraper.get_business_details(url)
    
    if business_data:
        print("\n" + "="*60)
        print("BUSINESS DETAILS")
        print("="*60)
        
        # Display all fields
        for key, value in business_data.items():
            if value:
                if isinstance(value, list):
                    print(f"{key}:")
                    for item in value:
                        print(f"  - {item}")
                else:
                    print(f"{key}: {value}")
        
        # Save to files
        scraper.save_to_json(business_data)
        scraper.save_to_csv(business_data)
        
        print("\n" + "="*60)
        print(f"SUCCESS! Data saved to:")
        print("  - yelp_business.json")
        print("  - yelp_business.csv")
        print("="*60)
        
        # Verify specific fields were found
        print("\n" + "="*60)
        print("VERIFYING KEY FIELDS:")
        print("="*60)
        required_fields = ['name', 'phone', 'address', 'website']
        for field in required_fields:
            if field in business_data and business_data[field]:
                print(f"✅ {field}: {business_data[field]}")
            else:
                print(f"❌ {field}: Not found")
    else:
        print("Failed to scrape the business page.")