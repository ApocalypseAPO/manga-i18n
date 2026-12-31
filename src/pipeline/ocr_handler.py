import logging
from modules.ocr.processor import OCRProcessor
from modules.utils.device import resolve_device
from modules.utils.language_utils import to_canonical_language_name

logger = logging.getLogger(__name__)


class OCRHandler:
    """Handles OCR processing with caching support."""
    
    def __init__(self, main_page, cache_manager, pipeline):
        self.main_page = main_page
        self.cache_manager = cache_manager
        self.pipeline = pipeline
        self.ocr = OCRProcessor()

    def OCR_image(self, single_block=False, *, page=None, image=None, selected=None):
        if page is None:
            if not self.main_page.image_viewer.hasPhoto():
                return
            image = self.main_page.image_viewer.get_image_array()
            blocks = self.main_page.blk_list
            selected = self.pipeline.get_selected_block() if single_block else None
            source_lang = to_canonical_language_name(self.main_page.s_combo.currentText(), self.main_page.lang_mapping)
        else:
            blocks = page["blk_list"]
            source_lang = page["source_lang"]
        if image is not None and blocks:
            ocr_model = self.main_page.settings_page.get_tool_selection('ocr')
            device = resolve_device(
                self.main_page.settings_page.is_gpu_enabled()
            )
            cache_key = self.cache_manager._get_ocr_cache_key(image, source_lang, ocr_model, device)
            
            if single_block:
                blk = selected
                if blk is None:
                    return
                
                # Check if block already has text to avoid redundant processing
                if hasattr(blk, 'text') and blk.text and blk.text.strip():
                    return
                
                # Check if we have cached results for this image/model/language
                if self.cache_manager._is_ocr_cached(cache_key):
                    # Check if block exists in cache (even if text is empty)
                    cached_text = self.cache_manager._get_cached_text_for_block(cache_key, blk)
                    if cached_text is not None:  # Block was processed before (even if text is empty)
                        blk.text = cached_text
                        logger.info(f"Using cached OCR result for block: '{cached_text}'")
                        return
                    else:
                        logger.info("Block not found in cache, processing single block...")
                        # Process just this single block
                        self.ocr.initialize(self.main_page, source_lang)
                        single_block_list = [blk]
                        self.ocr.process(image, single_block_list)
                        
                        # Update the cache with this new result using the cache manager's method
                        self.cache_manager.update_ocr_cache_for_block(cache_key, blk)
                        
                        logger.info(f"Processed single block and updated cache: '{blk.text}'")
                else:
                    # Run OCR on all blocks and cache the results
                    logger.info("No cached OCR results found, running OCR on entire page...")
                    self.ocr.initialize(self.main_page, source_lang)
                    # Create a mapping between original blocks and their copies
                    original_to_copy = {}
                    all_blocks_copy = []
                    
                    for original_blk in blocks:
                        copy_blk = original_blk.deep_copy()
                        all_blocks_copy.append(copy_blk)
                        # Use the original block's ID as the key for mapping
                        original_id = self.cache_manager._get_block_id(original_blk)
                        original_to_copy[original_id] = copy_blk
                    
                    if all_blocks_copy:  
                        self.ocr.process(image, all_blocks_copy)
                        # Cache using the original blocks to maintain consistent IDs
                        self.cache_manager._cache_ocr_results(cache_key, blocks, all_blocks_copy)
                        cached_text = self.cache_manager._get_cached_text_for_block(cache_key, blk)
                        blk.text = cached_text
                        logger.info(f"Cached OCR results and extracted text for block: {cached_text}")
            else:
                # For full page OCR, check if we can use cached results
                if self.cache_manager._can_serve_all_blocks_from_ocr_cache(cache_key, blocks):
                    # All blocks can be served from cache
                    self.cache_manager._apply_cached_ocr_to_blocks(cache_key, blocks)
                    logger.info(f"Using cached OCR results for all {len(blocks)} blocks")
                else:
                    # Need to run OCR and cache results
                    self.ocr.initialize(self.main_page, source_lang)
                    if blocks:  
                        self.ocr.process(image, blocks)
                        self.cache_manager._cache_ocr_results(cache_key, blocks)
                        logger.info("OCR completed and cached for %d blocks", len(blocks))
