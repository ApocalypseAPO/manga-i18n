from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from modules.translation.processor import Translator
from modules.utils.translator_utils import set_upper_case
from modules.utils.language_utils import to_canonical_language_name
from .cache_manager import CacheManager

if TYPE_CHECKING:
    from controller import MangaI18n
    from .main_pipeline import MangaI18nPipeline

logger = logging.getLogger(__name__)


class TranslationHandler:
    """Handles translation processing with caching support."""
    
    def __init__(
            self, 
            main_page: MangaI18n, 
            cache_manager: CacheManager, 
            pipeline: MangaI18nPipeline,
        ):
        
        self.main_page = main_page
        self.cache_manager = cache_manager
        self.pipeline = pipeline

    def translate_image(self, single_block=False, *, page=None, image=None, selected=None):
        if page is None:
            if not self.main_page.image_viewer.hasPhoto():
                return
            image = self.main_page.image_viewer.get_image_array()
            blocks = self.main_page.blk_list
            selected = self.pipeline.get_selected_block() if single_block else None
            source_lang = to_canonical_language_name(self.main_page.s_combo.currentText(), self.main_page.lang_mapping)
            target_lang = to_canonical_language_name(self.main_page.t_combo.currentText(), self.main_page.lang_mapping)
        else:
            blocks = page["blk_list"]
            source_lang = page["source_lang"]
            target_lang = page["target_lang"]
        settings_page = self.main_page.settings_page
        if image is not None and blocks:
            extra_context = settings_page.get_llm_settings()['extra_context']

            upper_case = settings_page.ui.uppercase_checkbox.isChecked()

            translator = Translator(self.main_page, source_lang, target_lang)
            
            # Get translation cache key
            translation_cache_key = self.cache_manager._get_translation_cache_key(
                image, source_lang, target_lang, translator.cache_key, extra_context
            )
            
            if single_block:
                blk = selected
                if blk is None:
                    return
                
                # Check if block already has translation to avoid redundant processing
                if hasattr(blk, 'translation') and blk.translation and blk.translation.strip():
                    return
                
                # Check if we have cached translation results for this image/translator/language combination
                if self.cache_manager._is_translation_cached(translation_cache_key):
                    # Check if block exists in cache and source text matches
                    cached_translation = self.cache_manager._get_cached_translation_for_block(translation_cache_key, blk)
                    if cached_translation is not None:  # Block was processed and source text matches
                        blk.translation = cached_translation
                        logger.info(f"Using cached translation result for block: '{cached_translation}'")
                        set_upper_case([blk], upper_case)
                        return
                    else:
                        logger.info("Block not found in cache or source text changed, processing single block...")
                    
                    # If we reach here, need to process the block
                    single_block_list = [blk]
                    translator.translate(single_block_list, image, extra_context)
                    
                    # Update the cache with this new result using the cache manager's method
                    self.cache_manager.update_translation_cache_for_block(translation_cache_key, blk)
                    
                    logger.info(f"Processed single block and updated cache: '{blk.translation}'")
                    set_upper_case([blk], upper_case)
                else:
                    # Run translation on all blocks and cache the results
                    logger.info("No cached translation results found, running translation on entire page...")
                    # Create a mapping between original blocks and their copies
                    all_blocks_copy = []
                    
                    for original_blk in blocks:
                        copy_blk = original_blk.deep_copy()
                        all_blocks_copy.append(copy_blk)
                    
                    if all_blocks_copy:  
                        translator.translate(all_blocks_copy, image, extra_context)
                        # Cache using the original blocks to maintain consistent IDs
                        self.cache_manager._cache_translation_results(translation_cache_key, blocks, all_blocks_copy)
                        cached_translation = self.cache_manager._get_cached_translation_for_block(translation_cache_key, blk)
                        blk.translation = cached_translation
                        logger.info(f"Cached translation results and extracted translation for block: {cached_translation}")
                    
                    set_upper_case([blk], upper_case)
            else:
                # For full page translation, check if we can use cached results
                if self.cache_manager._can_serve_all_blocks_from_translation_cache(translation_cache_key, blocks):
                    # All blocks can be served from cache with matching source text
                    self.cache_manager._apply_cached_translations_to_blocks(translation_cache_key, blocks)
                    logger.info(f"Using cached translation results for all {len(blocks)} blocks")
                else:
                    # Need to run translation and cache results
                    translator.translate(blocks, image, extra_context)
                    self.cache_manager._cache_translation_results(translation_cache_key, blocks)
                    logger.info("Translation completed and cached for %d blocks", len(blocks))
                
                set_upper_case(blocks, upper_case)
